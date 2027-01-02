"""Agent 2.5: Fact Verification Agent - Verify claims and cross-check facts."""
import logging
from datetime import UTC, datetime

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, joinedload

from src.config.settings import settings
from src.models.analysis import FactVerification, ImpactScore
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.entity_queries import predictable_entity_ids
from src.services.llm_service import is_provider_failure, llm_service, map_llm_calls
from src.services.news_records import is_recent, lock_unchanged
from src.utils.json_helpers import bounded_number, ensure_list, plain_text

logger = logging.getLogger(__name__)


def worth_verifying():
    """SQL criterion: the article matters enough, and is new enough, to have its facts checked.

    Uses the conditions that decide whether an article leads to predictions.
    All other articles cost an LLM call whose result nobody acts on.
    """
    return and_(
        ProcessedNews.news_id.in_(select(ImpactScore.news_id).where(
            ImpactScore.impact_score >= settings.min_prediction_impact_threshold,
            ImpactScore.entity_id.in_(predictable_entity_ids()),
        )),
        ProcessedNews.news_id.in_(select(RawNews.news_id).where(is_recent())),
    )


class FactVerificationAgent:
    """
    Agent 2.5: Fact Verification Agent

    Responsibilities:
    - Verify factual claims in articles
    - Cross-reference with historical data
    - Detect contradictions or inconsistencies
    - Assign credibility scores to claims
    - Flag potential misinformation
    """

    # Credibility recorded when there were no claims to check. Neutral by
    # construction: absence of claims is not evidence either way, and it must
    # not read as a verified-clean article.
    NO_CLAIMS_CREDIBILITY = 0.5

    # Claims sent to the model in one verification call.
    MAX_CLAIMS_PER_CALL = 10

    def __init__(self):
        """
        Initialize fact verification agent.

        Note: Uses scoped sessions internally for better isolation.
        """
        self.llm = llm_service

    @staticmethod
    def _claims_of(article: ProcessedNews) -> list:
        """Extracted claims for ``article``, as a list (possibly empty)."""
        key_facts = article.key_facts or []
        if not isinstance(key_facts, list):
            return []
        return key_facts

    def _claim_texts(self, article: ProcessedNews) -> list[str]:
        """The claims sent to the model, in the order of their numbers."""
        return [
            str(claim.get('fact', '')) if isinstance(claim, dict) else str(claim)
            for claim in self._claims_of(article)[:self.MAX_CLAIMS_PER_CALL]
        ]

    def _with_claim_text(self, article: ProcessedNews, verdicts: list) -> list:
        """Replace the claim numbers of a reply with the claims themselves.

        Having the model repeat every claim made up most of its answer.
        """
        texts = self._claim_texts(article)
        resolved = []
        for verdict in verdicts:
            number = verdict.get('number') if isinstance(verdict, dict) else None
            if isinstance(number, int) and 1 <= number <= len(texts):
                details = {key: value for key, value in verdict.items() if key != 'number'}
                verdict = {'claim': texts[number - 1], **details}
            resolved.append(verdict)
        return resolved

    def _verify_article_no_commit(self, db: Session, news_id: str) -> FactVerification:
        """
        Verify facts in an article without committing (for batch operations).

        Args:
            db: Database session
            news_id: UUID of article to verify

        Returns:
            FactVerification object (not yet committed)
        """
        # Fetch processed article with news relationship loaded
        article = db.scalar(select(ProcessedNews).options(
            joinedload(ProcessedNews.news)
        ).where(
            ProcessedNews.news_id == news_id
        ).limit(1))

        if not article:
            raise ValueError(f"Processed article {news_id} not found")

        return self._verify(article)

    def _verify(self, article: ProcessedNews) -> FactVerification:
        """Verify a loaded article. Needs no database, so it can run on a worker thread."""
        news_id = str(article.news_id)

        # An article with no extracted claims gives the model nothing to check.
        # Sending it anyway spent a full call to have claims invented or an
        # empty list returned, on every article whose content analysis fell
        # back. Record the fact that there was nothing to verify instead.
        if not self._claims_of(article):
            logger.info(f"Article {news_id} has no extracted claims, skipping LLM verification")
            return FactVerification(
                news_id=news_id,
                claims_verified=[],
                contradictions_found=False,
                contradiction_details=[],
                credibility_score=self.NO_CLAIMS_CREDIBILITY,
                verification_method='no_claims',
                verified_at=datetime.now(UTC),
                verification_notes='No extracted claims to verify.',
            )

        logger.info(f"Verifying facts in article {news_id}")

        # Build verification prompt
        prompt = self._build_verification_prompt(article)

        try:
            # Get LLM verification
            result = self.llm.generate_json(prompt, temperature=0.1)

            # Extract verification results
            claims_verified = self._with_claim_text(
                article, ensure_list(result.get('claims_verified'))
            )
            contradictions = ensure_list(result.get('contradictions'))
            credibility_score = bounded_number(
                result.get('overall_credibility'), 0.0, 1.0, 0.75
            )
            verification_notes = plain_text(result.get('notes')) or ''

            # Create verification record
            verification = FactVerification(
                news_id=news_id,
                claims_verified=claims_verified,
                contradictions_found=len(contradictions) > 0,
                contradiction_details=contradictions,
                credibility_score=credibility_score,
                verification_method='llm_cross_check',
                verified_at=datetime.now(UTC),
                verification_notes=verification_notes
            )

            logger.info(
                f"Verified {len(claims_verified)} claims in article {news_id}. "
                f"Credibility: {credibility_score:.2f}"
            )

            return verification

        except Exception as e:
            # Nothing was checked: left open, the article is verified later
            if is_provider_failure(e):
                raise
            logger.error(f"Error verifying article {news_id}: {e}")
            # Create fallback verification with default values
            verification = FactVerification(
                news_id=news_id,
                claims_verified=[],
                contradictions_found=False,
                contradiction_details=[],
                credibility_score=0.7,  # Neutral default
                verification_method='fallback',
                verified_at=datetime.now(UTC),
                verification_notes=f"Verification failed: {e!s}"
            )
            return verification

    def verify_article(self, news_id: str) -> FactVerification:
        """
        Verify facts in an article.

        DEPRECATED: Use process_batch() for better performance.

        Args:
            news_id: UUID of article to verify

        Returns:
            FactVerification object
        """
        from src.models.database import get_scoped_session

        with get_scoped_session() as db:
            verification = self._verify_article_no_commit(db, news_id)
            db.add(verification)
            return verification

    def _build_verification_prompt(self, article: ProcessedNews) -> str:
        """Build fact verification prompt."""
        facts_text = "\n".join(
            f"{number}. {claim}" for number, claim in enumerate(self._claim_texts(article), 1)
        )

        # Get title from news relationship (correct name in model)
        article_title = 'N/A'
        if hasattr(article, 'news') and article.news:
            article_title = article.news.title

        prompt = f"""Verify the factual accuracy of the claims in the financial news article at the end. Provide your response in JSON format:

{{
  "claims_verified": [
    {{
      "number": <number of the claim>,
      "verdict": "<verified, unverifiable or false>",
      "confidence": <certainty of the verdict, 0.0-1.0>,
      "reasoning": "<why, in at most 10 words; leave this field out if verified>"
    }}
  ],
  "contradictions": [
    {{
      "claim_1": "<first statement>",
      "claim_2": "<statement that contradicts it>",
      "severity": "<high, medium or low>"
    }}
  ],
  "overall_credibility": <credibility of the article, 0.0-1.0>,
  "notes": "<one sentence>"
}}

Leave "contradictions" empty unless two claims contradict each other.

Verification Criteria:
1. Internal consistency - Do claims contradict each other?
2. Plausibility - Are claims realistic given market context?
3. Specificity - Are claims specific or vague?
4. Source reliability - Consider the news source

Article Title: {article_title}

Key Facts Claimed:
{facts_text}

Event Type: {article.event_type}

Respond ONLY with JSON, on one line without indentation."""

        return prompt

    def process_batch(self, limit: int = 10) -> dict:
        """
        Process batch of articles for fact verification with optimized single transaction.

        Args:
            limit: Maximum number of articles to process

        Returns:
            Statistics dictionary
        """
        from src.models.database import get_scoped_session

        with get_scoped_session() as db:
            # Find processed articles without verification
            articles = db.scalars(select(ProcessedNews).options(
                joinedload(ProcessedNews.news)
            ).outerjoin(
                FactVerification,
                ProcessedNews.news_id == FactVerification.news_id
            ).where(
                FactVerification.verification_id.is_(None),
                worth_verifying(),
            ).order_by(
                ProcessedNews.processing_timestamp.desc()
            ).limit(limit)).all()

            db.expunge_all()  # keep the loaded articles usable after the commit

        logger.info(f"Verifying {len(articles)} articles")

        stats = {
            'processed': 0,
            'high_credibility': 0,  # >= 0.8
            'medium_credibility': 0,  # 0.6 - 0.8
            'low_credibility': 0,  # < 0.6
            'contradictions_found': 0,
            'errors': 0
        }
        if not articles:
            return stats

        # The calls run in parallel and with no transaction open
        results = map_llm_calls(self._verify, articles, self.llm.concurrency)

        verifications = []
        for article, verification in zip(articles, results, strict=True):
            if isinstance(verification, Exception):
                stats['errors'] += 1
                logger.error(f"Error verifying article {article.news_id}: {verification}")
                continue
            verifications.append(verification)

        with get_scoped_session() as db:
            unchanged = lock_unchanged(db, [article.news for article in articles])
            # Articles that changed meanwhile are verified again later
            verifications = [v for v in verifications if str(v.news_id) in unchanged]
            db.bulk_save_objects(verifications)

        # Count what was stored
        for verification in verifications:
            stats['processed'] += 1

            # Categorize by credibility
            if verification.credibility_score >= 0.8:
                stats['high_credibility'] += 1
            elif verification.credibility_score >= 0.6:
                stats['medium_credibility'] += 1
            else:
                stats['low_credibility'] += 1

            if verification.contradictions_found:
                stats['contradictions_found'] += 1

        logger.info(f"Fact verification complete. Stats: {stats}")
        return stats

    def get_statistics(self) -> dict:
        """Get fact verification statistics."""
        from src.models.database import get_scoped_session

        with get_scoped_session() as db:
            total_verified = db.scalar(select(func.count()).select_from(FactVerification))

            if total_verified == 0:
                return {
                    'total_verified': 0,
                    'avg_credibility': 0.0,
                    'contradictions_found': 0,
                    'high_credibility_pct': 0.0
                }

            # Average credibility
            avg_cred = db.scalar(select(
                func.avg(FactVerification.credibility_score)
            )) or 0.0

            # Contradictions count
            contradictions = db.scalar(select(func.count()).select_from(FactVerification).where(
                FactVerification.contradictions_found > 0  # integer column
            ))

            # High credibility percentage
            high_cred = db.scalar(select(func.count()).select_from(FactVerification).where(
                FactVerification.credibility_score >= 0.8
            ))

            return {
                'total_verified': total_verified,
                'avg_credibility': float(avg_cred),
                'contradictions_found': contradictions,
                'high_credibility_pct': (high_cred / total_verified * 100) if total_verified > 0 else 0.0,
                'by_method': self._get_method_breakdown(db)
            }

    def _get_method_breakdown(self, db: Session) -> dict:
        """Get breakdown by verification method."""
        methods = db.execute(select(
            FactVerification.verification_method,
            func.count(FactVerification.verification_id).label('count')
        ).group_by(FactVerification.verification_method)).all()

        return dict(methods)
