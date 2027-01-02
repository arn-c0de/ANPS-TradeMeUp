"""Agent 4.5: Surprise Quantification Agent."""
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pandas as pd
from sqlalchemy import ColumnElement, and_, delete, func, select

from src.models.analysis import ImpactScore, SignalDecayModel, SurpriseScore
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.market_data import WARM_UP_WORKERS, market_data

logger = logging.getLogger(__name__)

SURPRISE_EVENT_TYPES = ('earnings', 'guidance')

# An article counts as news about a report that came out this long before it
MAX_REPORT_AGE = timedelta(days=5)

# Results can reach the data provider after the article. Later than this they
# are not looked up any more.
LOOKUP_WINDOW = timedelta(days=3)

MIN_EARLIER_REPORTS = 4


def _direct_company() -> ColumnElement[bool]:
    """Condition on NewsEntityMapping: a company the article is about."""
    return and_(
        NewsEntityMapping.exposure_type == 'direct',
        NewsEntityMapping.entity_id.in_(
            select(Entity.entity_id).where(Entity.entity_type == 'company')
        ),
    )


def surprise_pending() -> ColumnElement[bool]:
    """Condition on ProcessedNews: recent earnings news about one company, without a score.

    A score belongs to an article and not to a company, so it would be ambiguous
    for an article about several.
    """
    companies = select(func.count(NewsEntityMapping.mapping_id)).where(
        NewsEntityMapping.news_id == ProcessedNews.news_id, _direct_company()
    ).correlate(ProcessedNews).scalar_subquery()
    # Correlated by name, as the query around it may contain surprise_scores too
    scored = select(SurpriseScore.surprise_id).where(
        SurpriseScore.news_id == ProcessedNews.news_id
    ).correlate(ProcessedNews).exists()
    return and_(
        ProcessedNews.event_type.in_(SURPRISE_EVENT_TYPES),
        ProcessedNews.news_id.in_(select(RawNews.news_id).where(
            RawNews.published_at >= datetime.now(UTC) - LOOKUP_WINDOW
        )),
        ~scored,
        companies == 1,
    )


class SurpriseQuantificationAgent:
    """
    Agent 4.5: Surprise Quantification Agent

    Responsibilities:
    - Look up the reported earnings an article is about
    - Compare to consensus estimates
    - Calculate surprise magnitude
    - Normalize surprises
    """

    # Typical surprises, for companies with too few past reports of their own
    HISTORICAL_STD = {
        'eps': 0.10,  # $0.10 typical surprise
        'revenue': 500,  # $500M typical surprise
        'guidance': 0.15
    }

    def __init__(self):
        """
        Initialize surprise quantification agent.

        Note: Uses scoped sessions internally for better isolation.
        """

    def _usual_surprise(self, earlier: pd.DataFrame, estimate: float) -> float:
        """How far the reports of a company usually miss the estimate, in dollars per share."""
        if len(earlier) >= MIN_EARLIER_REPORTS:
            # Around zero, not around their mean: a company that always beats the
            # estimate by the same amount surprises nobody when it does so again
            misses = earlier['reported'] - earlier['estimate']
            usual = float(((misses ** 2).sum() / (len(misses) - 1)) ** 0.5)
        else:
            usual = self.HISTORICAL_STD['eps']
        # Estimates met to the cent every time must not turn one cent into a shock
        return max(usual, 0.01, 0.01 * abs(estimate))

    def _estimate_market_priced_in(
        self,
        surprise_normalized: float
    ) -> float:
        """
        Estimate how much of the surprise was already priced in.

        This would ideally use options implied volatility.
        For MVP, use heuristic.

        Args:
            surprise_normalized: Surprise in std devs

        Returns:
            Portion already priced in (0-1)
        """
        # Heuristic: Larger surprises are less priced in
        if abs(surprise_normalized) > 2.0:
            return 0.1  # Only 10% priced in for huge surprises
        elif abs(surprise_normalized) > 1.0:
            return 0.3  # 30% priced in for large surprises
        else:
            return 0.5  # 50% priced in for moderate surprises

    def _determine_expected_reaction(
        self,
        surprise_normalized: float
    ) -> str:
        """
        Determine expected market reaction based on surprise.

        Args:
            surprise_normalized: Surprise in std devs

        Returns:
            Reaction description
        """
        if surprise_normalized > 2.0:
            return "positive_strong"
        elif surprise_normalized > 1.0:
            return "positive_moderate"
        elif surprise_normalized > 0.3:
            return "positive_weak"
        elif surprise_normalized < -2.0:
            return "negative_strong"
        elif surprise_normalized < -1.0:
            return "negative_moderate"
        elif surprise_normalized < -0.3:
            return "negative_weak"
        else:
            return "neutral"

    def calculate_surprise(
        self,
        actual: float,
        expected: float,
        metric_name: str = 'eps'
    ) -> dict:
        """
        Calculate surprise score.

        Args:
            actual: Actual reported value
            expected: Expected/consensus value
            metric_name: Type of metric (eps, revenue, etc.)

        Returns:
            Dictionary with surprise details
        """
        surprise_raw = actual - expected
        # Only the percentage is undefined for a break-even consensus; the
        # surprise itself is still real.
        surprise_pct = (surprise_raw / abs(expected)) * 100 if expected != 0 else None

        # Normalize by historical std
        std = self.HISTORICAL_STD.get(metric_name, 0.1)
        surprise_normalized = surprise_raw / std if std > 0 else 0

        # Determine magnitude
        abs_norm = abs(surprise_normalized)
        if abs_norm > 2.0:
            magnitude = 'extreme'
        elif abs_norm > 1.0:
            magnitude = 'large'
        elif abs_norm > 0.3:
            magnitude = 'moderate'
        else:
            magnitude = 'small'

        return {
            'surprise_raw': surprise_raw,
            'surprise_pct': surprise_pct,
            'surprise_normalized': surprise_normalized,
            'magnitude': magnitude,
            'expected_reaction': self._determine_expected_reaction(surprise_normalized)
        }

    def _score(
        self, news_id: uuid.UUID, published_at: datetime, reports: pd.DataFrame | None
    ) -> SurpriseScore | None:
        """Surprise of the report an article is about, or None if there is no such report.

        Only reports older than the article count: the result of a later one was
        not known to its readers.
        """
        if reports is None:
            return None
        known = reports[reports.index <= published_at]
        if known.empty or known.index[-1] < published_at - MAX_REPORT_AGE:
            return None

        reported, estimate = (float(known[column].iloc[-1]) for column in ('reported', 'estimate'))
        surprise = reported - estimate
        normalized = surprise / self._usual_surprise(known.iloc[:-1], estimate)
        priced_in = self._estimate_market_priced_in(normalized)
        return SurpriseScore(
            surprise_id=uuid.uuid4(),
            news_id=news_id,
            metric='eps',
            actual=reported,
            consensus=estimate,
            surprise_raw=surprise,
            surprise_normalized=normalized,
            surprise_percentile=min(max(0.5 + normalized / 6.0, 0.0), 1.0),  # rough approximation
            market_priced_in=priced_in,
            true_surprise=surprise * (1 - priced_in),
            expected_reaction=self._determine_expected_reaction(normalized),
            created_at=datetime.now(UTC),
        )

    def process_batch(self, limit: int = 20) -> dict:
        """
        Score recent earnings news against the estimates of the analysts.

        Args:
            limit: Maximum number of articles to process

        Returns:
            Statistics dictionary
        """
        from src.models.database import get_scoped_session

        with get_scoped_session() as db:
            articles = db.execute(
                select(RawNews.news_id, RawNews.published_at, func.min(NewsEntityMapping.entity_id))
                .join(ProcessedNews, RawNews.news_id == ProcessedNews.news_id)
                .join(NewsEntityMapping, RawNews.news_id == NewsEntityMapping.news_id)
                .where(surprise_pending(), _direct_company())
                .group_by(RawNews.news_id, RawNews.published_at)
                # Articles without a report stay open. Newest first, more of
                # them than the limit kept older articles from ever being read.
                .order_by(func.random())
                .limit(limit)
            ).all()

        # Downloaded with no transaction open
        tickers = {ticker for _, _, ticker in articles}
        with ThreadPoolExecutor(WARM_UP_WORKERS, "earnings") as pool:
            reports = dict(zip(tickers, pool.map(market_data.get_earnings, tickers), strict=True))

        scores = []
        errors = 0
        for news_id, published_at, ticker in articles:
            try:
                score = self._score(news_id, published_at, reports[ticker])
            except Exception as e:
                errors += 1
                logger.error(f"Error scoring the surprise of {news_id}: {e}")
                continue
            if score:
                scores.append(score)
                logger.info(
                    f"{ticker} reported {score.actual} against {score.consensus} expected "
                    f"({score.surprise_normalized:+.1f} std devs)"
                )

        with get_scoped_session() as db:
            # Maintenance may have deleted an article in the meantime
            kept = set(db.scalars(
                select(RawNews.news_id).where(RawNews.news_id.in_([s.news_id for s in scores]))
            )) if scores else set()
            db.add_all([score for score in scores if score.news_id in kept])
            # The impact is usually scored before the result is known. It counts the
            # surprise, so the next phase repeats it, unless a prediction was made from it.
            outdated = [news_id for news_id in kept if not db.scalar(select(
                Prediction.prediction_id
            ).where(Prediction.related_news_ids.contains([str(news_id)])).limit(1))]
            for model in (ImpactScore, SignalDecayModel) if outdated else ():
                db.execute(delete(model).where(model.news_id.in_(outdated)))

        # Articles without a report stay open, so they do not count as processed
        stats = {'processed': len(kept), 'surprises_found': len(kept), 'errors': errors}
        logger.info(f"Surprise quantification complete. Stats: {stats}")
        return stats

    def get_statistics(self) -> dict:
        """Get surprise statistics."""
        from src.models.database import get_scoped_session

        with get_scoped_session() as db:
            total_surprises = db.scalar(select(func.count()).select_from(SurpriseScore))

            # Count by metric
            by_metric = db.execute(select(
                SurpriseScore.metric,
                func.count(SurpriseScore.surprise_id).label('count')
            ).group_by(SurpriseScore.metric)).all()

            # Average surprise magnitude
            avg_surprise = db.scalar(select(
                func.avg(func.abs(SurpriseScore.surprise_normalized))
            ))

            # Largest surprises
            top_surprises = db.execute(select(
                SurpriseScore.news_id,
                SurpriseScore.metric,
                SurpriseScore.surprise_normalized,
                SurpriseScore.expected_reaction
            ).where(
                SurpriseScore.surprise_normalized.isnot(None)
            ).order_by(
                func.abs(SurpriseScore.surprise_normalized).desc()
            ).limit(10)).all()

            return {
                'total_surprises': total_surprises,
                'by_metric': dict(by_metric),
                'avg_surprise_magnitude': float(avg_surprise) if avg_surprise else 0.0,
                'top_surprises': [
                    {
                        'news_id': str(nid),
                        'metric': metric,
                        'surprise_std_devs': float(surprise),
                        'expected_reaction': reaction
                    }
                    for nid, metric, surprise, reaction in top_surprises
                ]
            }
