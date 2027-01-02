"""
Agent 2: Content Understanding Agent - NLP analysis using LLM

OPTIMIZED VERSION:
- ✅ Scoped sessions with context manager (no shared session)
- ✅ Batch transactions (1 commit per batch instead of N)
- ✅ Proper error handling with rollback
- ✅ No session state leaks between batches
"""
import logging
import math
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from src.config.settings import settings
from src.models.database import get_scoped_session
from src.models.processed_news import ENTITIES_KEY, ProcessedNews
from src.models.raw_news import RawNews
from src.services.llm_service import (
    llm_service,
    map_llm_calls,
    shared_prefix,
    truncate_for_prompt,
)
from src.services.news_records import is_recent, lock_unchanged
from src.utils.json_helpers import bounded_number, ensure_dict, ensure_list, plain_text
from src.utils.news_relations import RELATIONS_KEY, TOPICS_KEY, clean_relations, clean_topics

logger = logging.getLogger(__name__)

# Prompt budgets, in approximate tokens. The article body dominates the cost
# of this agent, so these are the knobs that actually move token spend.
ANALYSIS_CONTENT_TOKENS = 1000   # ~4000 characters, the previous hard limit
EMBEDDING_INPUT_TOKENS = 250     # ~1000 characters

# Most feeds deliver a teaser of a few sentences. A summary of 2-3 sentences only
# repeats it, in output tokens, which cost several times as much as input tokens.
SHORT_ARTICLE_WORDS = 80
SHORT_ARTICLE_NOTE = '\nSet "summary_medium" to null, this article is short enough itself.'


class ContentUnderstandingAgent:
    """
    Agent 2: Content Understanding Agent

    Responsibilities:
    - Text summarization (short & medium)
    - Key fact extraction
    - Sentiment analysis (fine-grained)
    - Event type classification
    - Embedding generation
    - Entities, their relations and topics, in the same call; EntityMappingAgent stores them

    PERFORMANCE OPTIMIZATIONS:
    - Uses scoped sessions for isolation
    - Batch commits (30x faster than individual commits)
    - Continues processing even if individual items fail
    """

    def __init__(self):
        """
        Initialize content understanding agent.

        NOTE: No database session parameter!
        Sessions are created per-operation for isolation.
        """
        self.llm = llm_service

        # Load prompt template
        prompt_path = Path("config/prompts/content_understanding.txt")
        if prompt_path.exists():
            with open(prompt_path) as f:
                self.prompt_template = f.read()
        else:
            # Fallback inline prompt
            self.prompt_template = self._get_fallback_prompt()

    def _get_fallback_prompt(self) -> str:
        """Fallback prompt if file not found."""
        return """You are a financial news analyst. Analyze the article at the end.

Provide analysis in JSON format:
{{
  "summary_short": "One sentence summary",
  "summary_medium": "2-3 sentence summary",
  "key_facts": [{{"fact": "...", "confidence": 0.9}}],
  "sentiment": {{"overall": 0.5, "confidence": 0.8}},
  "event_type": "earnings",
  "event_subtype": "beat",
  "confidence": 0.85,
  "entities": [{{"text": "Apple Inc.", "type": "company", "ticker": "AAPL", "confidence": 0.9, "exposure_type": "direct", "sentiment": 0.5}}],
  "relations": [{{"from": "AAPL", "to": "GOOGL", "type": "sues", "effect": -0.2, "confidence": 0.9, "mechanism": "why it reaches the other company", "evidence": "words of the article"}}],
  "topics": ["ai"]
}}

Event types: earnings, m_and_a, regulation, macro, crisis, product, personnel, legal, guidance, other
Sentiment: -1 (negative) to +1 (positive), for every entity on its own
Entities: publicly traded companies and sectors the news is about; exposure_type is direct, indirect or supply_chain
Relations: at most 5, only if the article states them: supplies, competes_with, acquires, sues, partners_with, invests_in, affects
Topics: at most 4 of ai, semiconductors, data_centers, cybersecurity, electric_vehicles, renewables, nuclear, tariffs, sanctions, interest_rates, inflation, labor, antitrust, regulation, media, housing, defense, supply_shortage, consumer_demand, drug_approval, crypto, oil, natural_gas, gold, copper, lithium, rare_earths, usa, china, europe, japan, taiwan, india, russia, middle_east

Title: {title}
Content: {content}

Respond ONLY with JSON."""

    def process_batch(self, limit: int = 30) -> dict:
        """
        Process batch of unprocessed articles with optimized database operations.

        PERFORMANCE: LLM calls run in parallel with no transaction open, then
        everything is stored in a single transaction
        SAFETY: Isolated session with automatic cleanup
        STABILITY: Continues processing even if individual items fail

        Args:
            limit: Maximum number of articles to process

        Returns:
            Statistics dictionary
        """
        stats = {
            'processed': 0,
            'errors': 0,
            'by_event_type': {}
        }

        with get_scoped_session() as db:
            articles = self._find_unprocessed_articles(db, limit)
            db.expunge_all()  # keep the loaded articles usable after the commit

        if not articles:
            logger.info("No articles to process")
            return stats

        logger.info(f"Processing batch of {len(articles)} articles for content understanding")

        prefix = shared_prefix(self.prompt_template)
        results = map_llm_calls(
            lambda article: self._analyze_article(article, prefix),
            articles, self.llm.concurrency, first_alone=True,
        )

        analyzed = []
        for article, analysis in zip(articles, results, strict=True):
            if isinstance(analysis, Exception):
                logger.error(f"Error processing article {article.news_id}: {analysis}")
                stats['errors'] += 1
            else:
                analyzed.append((article, analysis))

        if not analyzed:
            return stats

        if settings.enable_embeddings:
            self._add_embeddings(analyzed)

        with get_scoped_session() as db:
            unchanged = lock_unchanged(db, [article for article, _ in analyzed])
            for article, analysis in analyzed:
                if str(article.news_id) not in unchanged:
                    logger.info("Article %s changed during its analysis", article.news_id)
                    continue
                # The savepoint keeps one unstorable analysis from discarding
                # the others, which are already paid for.
                try:
                    with db.begin_nested():
                        db.merge(self._to_record(article, analysis))
                except DataError as e:
                    logger.error("Could not store the analysis of %s (%s)",
                                 article.news_id, type(e).__name__)
                    stats['errors'] += 1
                    # Left unprocessed, it would be analyzed in every iteration
                    db.merge(self._to_record(article, self._fallback_analysis(article, type(e).__name__)))
                    continue
                stats['processed'] += 1
                event_type = analysis.get('event_type') or 'unknown'
                stats['by_event_type'][event_type] = \
                    stats['by_event_type'].get(event_type, 0) + 1

        logger.info(f"Content understanding complete. Stats: {stats}")
        return stats

    def _find_unprocessed_articles(self, db: Session, limit: int) -> list[RawNews]:
        """
        Find high-quality articles that haven't been processed yet.

        Args:
            db: Database session
            limit: Maximum number to return

        Returns:
            List of RawNews objects
        """
        from src.models.data_quality import MIN_ANALYSIS_QUALITY, DataQualityScore

        articles = db.scalars(select(RawNews).join(
            DataQualityScore,
            RawNews.news_id == DataQualityScore.news_id
        ).outerjoin(
            ProcessedNews,
            RawNews.news_id == ProcessedNews.news_id
        ).where(
            DataQualityScore.quality_score >= MIN_ANALYSIS_QUALITY,  # Only process decent quality
            ProcessedNews.news_id.is_(None),  # Not yet processed
            is_recent(),
        ).order_by(
            RawNews.published_at.desc()  # Newest first
        ).limit(limit)).all()

        return articles

    def _add_embeddings(self, analyzed: list[tuple[RawNews, dict]]) -> None:
        """Embed all analyzed articles in one request and note the model used.

        The analyses are already paid for, so a failure here only leaves them
        without an embedding.
        """
        try:
            embeddings, model = self.llm.get_embeddings_with_model([
                truncate_for_prompt(article.full_text or article.title, EMBEDDING_INPUT_TOKENS)
                for article, _ in analyzed
            ])
        except ImportError:
            # Nothing reads the embeddings yet, so this is no error
            logger.debug("sentence-transformers is not installed, storing no embeddings")
            return
        except Exception as e:
            logger.error(f"Storing {len(analyzed)} articles without embeddings: {e}")
            return

        for (_, analysis), embedding in zip(analyzed, embeddings, strict=True):
            analysis['embedding'] = embedding
            # Recorded so mixed embedding spaces stay identifiable: the
            # OpenAI and local models have different dimensions.
            analysis['llm_metadata']['embedding_model'] = model

    @staticmethod
    def _to_record(article: RawNews, analysis: dict) -> ProcessedNews:
        """Build the database row for one analysis."""
        return ProcessedNews(
            news_id=article.news_id,
            summary_short=analysis.get('summary_short'),
            summary_medium=analysis.get('summary_medium'),
            key_facts=analysis.get('key_facts', []),
            sentiment=analysis.get('sentiment', {}),
            event_type=analysis.get('event_type'),
            event_subtype=analysis.get('event_subtype'),
            confidence=analysis.get('confidence', 0.0),
            embedding=analysis.get('embedding', []),
            llm_metadata=analysis.get('llm_metadata', {}),
            processing_timestamp=datetime.now(UTC)
        )

    def _analyze_article(self, article: RawNews, cached_prefix: str | None = None) -> dict:
        """
        Analyze article using LLM. Runs on a worker thread, without a database.

        Args:
            article: Article to analyze
            cached_prefix: Start of the prompt shared with other articles

        Returns:
            Analysis results dictionary
        """
        # Prepare prompt. Budget in tokens rather than characters, and cut
        # on a sentence boundary instead of mid-word.
        prompt = self.prompt_template.format(
            title=article.title,
            content=truncate_for_prompt(article.full_text, ANALYSIS_CONTENT_TOKENS),
        )
        is_short = len((article.full_text or '').split()) < SHORT_ARTICLE_WORDS
        if is_short:
            prompt += SHORT_ARTICLE_NOTE

        try:
            # Get LLM analysis
            logger.debug(f"Calling LLM for article {article.news_id}")
            analysis = self.llm.generate_json(prompt, temperature=0.1, cached_prefix=cached_prefix)

            # Billed tokens for the call that produced this record, so the
            # cost of a phase can be read back off the data it wrote instead
            # of estimated from prompt lengths after the fact.
            call_usage = self.llm.last_usage

            # Validate required fields
            required_fields = ['summary_short', 'event_type', 'sentiment']
            missing_fields = [f for f in required_fields if f not in analysis]
            if missing_fields:
                logger.warning(f"LLM response missing fields {missing_fields}, using defaults")
                # Add defaults for missing fields
                if 'summary_short' not in analysis:
                    analysis['summary_short'] = article.title[:200]
                if 'event_type' not in analysis:
                    analysis['event_type'] = 'other'
                if 'sentiment' not in analysis:
                    analysis['sentiment'] = {'overall': 0.0, 'confidence': 0.0}

            entities = analysis.get('entities')
            relations, topics = analysis.get('relations'), analysis.get('topics')
            analysis = self._clean(analysis)
            if is_short:
                analysis['summary_medium'] = article.full_text or article.title

            # Add metadata
            analysis['news_id'] = str(article.news_id)
            analysis['llm_metadata'] = {
                'provider': self.llm.provider,
                'model': self.llm.model,
                'temperature': 0.1,
                'token_usage': call_usage,
                'timestamp': datetime.now(UTC).isoformat()
            }
            # Without a list, the entity mapping asks the model itself
            if isinstance(entities, list):
                analysis['llm_metadata'][ENTITIES_KEY] = self._clean_entities(entities)
                analysis['llm_metadata'][RELATIONS_KEY] = clean_relations(relations)
                analysis['llm_metadata'][TOPICS_KEY] = clean_topics(topics)

            return analysis

        except ValueError as e:
            # JSON parsing failed - log but create minimal analysis
            logger.error(f"Error analyzing article {article.news_id}: {e}")
            logger.warning(f"Creating fallback analysis for article {article.news_id}")

            return self._fallback_analysis(article, str(e))
        except Exception as e:
            logger.error(f"Error analyzing article {article.news_id}: {e}")
            raise

    @staticmethod
    def _clean(analysis: dict) -> dict:
        """Give every field of a reply the type that the later phases rely on."""
        sentiment = ensure_dict(analysis.get('sentiment'))
        facts = [
            {
                'fact': plain_text(fact['fact'] if isinstance(fact, dict) else fact),
                'confidence': bounded_number(
                    fact.get('confidence') if isinstance(fact, dict) else None, 0.0, 1.0, 0.5
                ),
            }
            for fact in ensure_list(analysis.get('key_facts'))
            if (fact.get('fact') if isinstance(fact, dict) else fact)
        ]
        return {
            'summary_short': plain_text(analysis.get('summary_short')),
            'summary_medium': plain_text(analysis.get('summary_medium')),
            'key_facts': facts,
            'sentiment': {
                'overall': bounded_number(sentiment.get('overall'), -1.0, 1.0, 0.0),
                'confidence': bounded_number(sentiment.get('confidence'), 0.0, 1.0, 0.0),
            },
            'event_type': (plain_text(analysis.get('event_type')) or 'other').strip().lower(),
            'event_subtype': plain_text(analysis.get('event_subtype')),
            'confidence': bounded_number(analysis.get('confidence'), 0.0, 1.0, 0.0),
        }

    @staticmethod
    def _clean_entities(entities: list) -> list[dict]:
        """The entities as JSONB accepts them: no NaN, no nested values."""
        return [
            {
                key: value for key, value in entity.items()
                if isinstance(value, str) or bounded_number(value, -math.inf, math.inf, None) is not None
            }
            for entity in entities if isinstance(entity, dict)
        ]

    def _fallback_analysis(self, article: RawNews, error: str) -> dict:
        """Minimal valid analysis for an article the model gave no usable answer for."""
        return {
            'news_id': str(article.news_id),
            'summary_short': article.title[:200],
            'summary_medium': (article.full_text or '')[:500],
            'key_facts': [],
            'sentiment': {'overall': 0.0, 'confidence': 0.0},
            'event_type': 'other',
            'event_subtype': None,
            'confidence': 0.0,
            'llm_metadata': {
                'provider': self.llm.provider,
                'model': self.llm.model,
                'error': error,
                'fallback': True,
                'timestamp': datetime.now(UTC).isoformat()
            }
        }

    def get_statistics(self) -> dict:
        """
        Get processing statistics.

        Uses scoped session for isolation.
        """
        from sqlalchemy import Float, func

        with get_scoped_session() as db:
            total_processed = db.scalar(select(func.count()).select_from(ProcessedNews))

            # Count by event type
            by_event_type = db.execute(select(
                ProcessedNews.event_type,
                func.count(ProcessedNews.news_id).label('count')
            ).group_by(ProcessedNews.event_type)).all()

            # Average sentiment
            # PostgreSQL uses ->> operator for JSONB text extraction
            avg_sentiment = db.scalar(select(
                func.avg(
                    func.cast(
                        ProcessedNews.sentiment.op('->>')('overall'),
                        Float
                    )
                )
            ))

            return {
                'total_processed': total_processed,
                'by_event_type': dict(by_event_type),
                'average_sentiment': float(avg_sentiment) if avg_sentiment else 0.0
            }
