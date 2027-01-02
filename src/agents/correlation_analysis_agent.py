"""Agent 5.6: Correlation Analysis Agent - Analyze entity correlations and relationships."""
import logging
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from typing import NamedTuple

import numpy as np
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from src.models.entities import Entity, EntityRelationship
from src.models.predictions import MarketData
from src.services.entity_queries import most_mentioned_companies
from src.services.market_data import market_data

logger = logging.getLogger(__name__)


# Companies whose prices are downloaded and compared with each other
MAX_COMPARED_COMPANIES = 100

# Returns of the last month, to notice two shares that stopped moving together
RECENT_RETURNS = 20


class DailyClose(NamedTuple):
    """Close of one trading day, with the attribute names of MarketData."""

    timestamp: date
    close: float


# How long a correlation outlives missing prices of the other company
KEEP_UNCHECKED = timedelta(days=7)


class CorrelationAnalysisAgent:
    """
    Agent 5.6: Correlation Analysis Agent

    Responsibilities:
    - Calculate price correlations between entities
    - Identify sector and industry relationships
    - Track correlation changes over time
    - Detect unusual correlation patterns
    """

    def __init__(self):
        """
        Initialize correlation analysis agent.

        Note: Uses scoped sessions internally for better isolation.
        """
        self._correlation_cache = {}

    def calculate_price_correlation(
        self,
        db: Session,
        entity_1: str,
        entity_2: str,
        lookback_days: int = 90
    ) -> float | None:
        """
        Calculate price correlation between two entities.

        Args:
            db: Database session
            entity_1: First entity ID (ticker)
            entity_2: Second entity ID (ticker)
            lookback_days: Historical period for calculation

        Returns:
            Correlation coefficient (-1 to 1) or None
        """
        # Cache key
        cache_key = f"{entity_1}:{entity_2}:{lookback_days}"
        if cache_key in self._correlation_cache:
            return self._correlation_cache[cache_key]

        bars = self._load_bars(db, {entity_1, entity_2}, lookback_days)
        correlation = self._correlate(bars.get(entity_1, []), bars.get(entity_2, []))
        if correlation is None:
            logger.debug(f"No usable correlation for {entity_1}/{entity_2}")
            return None
        self._correlation_cache[cache_key] = correlation
        return correlation

    @staticmethod
    def _load_bars(db: Session, tickers, lookback_days: int) -> dict[str, list]:
        """Load (timestamp, close) bars for all ``tickers`` in one query."""
        cutoff = datetime.now(UTC) - timedelta(days=lookback_days)
        bars: dict[str, list] = {}
        for bar in db.execute(select(
            MarketData.ticker, MarketData.timestamp, MarketData.close
        ).where(
            MarketData.ticker.in_(tickers),
            MarketData.timestamp >= cutoff
        ).order_by(MarketData.timestamp)):
            bars.setdefault(bar.ticker, []).append(bar)
        return bars

    @staticmethod
    def _download_bars(tickers: list[str]) -> dict[str, list]:
        """Daily closes of the last three months for every ticker that has any.

        Keyed by trading day: exchanges stamp the same day with different times.
        The current day is left out, as its price still moves.
        """
        market_data.warm_up(tickers, period="3mo", quotes=False)
        today = datetime.now(UTC).date()
        bars = {}
        for ticker in tickers:
            history = market_data.get_historical_data(ticker, period="3mo", interval="1d")
            if history is None or history.empty:
                continue
            closes = history['Close'].dropna()
            bars[ticker] = [
                DailyClose(moment.date(), float(close))
                for moment, close in closes.items() if moment.date() < today
            ]
        return bars

    def _correlate(self, data_1: list, data_2: list) -> float | None:
        """Correlate the returns of two bar series; None if that is undefined."""
        if len(data_1) < 20 or len(data_2) < 20:
            return None

        # Pair the series by timestamp. Cutting both to the same length compared
        # different days as soon as one ticker had a gap or a shorter history.
        returns_1, returns_2 = self._aligned_returns(data_1, data_2)
        if len(returns_1) < 20:
            return None

        # Calculate correlation
        try:
            correlation = np.corrcoef(returns_1, returns_2)[0, 1]
            if np.isnan(correlation):
                # A constant series has zero variance, so corrcoef is undefined
                return None
            return float(correlation)
        except Exception as e:
            logger.error(f"Error calculating correlation: {e}")
            return None

    def _recent_correlation(self, data_1: list, data_2: list) -> float | None:
        """Correlation of the last RECENT_RETURNS common returns; None if undefined."""
        recent = [returns[-RECENT_RETURNS:] for returns in self._aligned_returns(data_1, data_2)]
        if len(recent[0]) < RECENT_RETURNS or not all(np.std(returns) for returns in recent):
            return None
        return float(np.corrcoef(*recent)[0, 1])

    @staticmethod
    def _aligned_returns(bars_1: list, bars_2: list) -> tuple[list[float], list[float]]:
        """Close-to-close returns of both series over their common timestamps.

        Bars without a positive close are ignored, so a bad tick can neither
        raise ZeroDivisionError nor shift one series against the other.
        """
        closes_1, closes_2 = (
            {bar.timestamp: bar.close for bar in bars if bar.close and bar.close > 0}
            for bars in (bars_1, bars_2)
        )
        common = sorted(closes_1.keys() & closes_2.keys())
        returns_1, returns_2 = (
            [closes[end] / closes[start] - 1.0 for start, end in pairwise(common)]
            for closes in (closes_1, closes_2)
        )
        return returns_1, returns_2

    def analyze_entity_relationships(
        self,
        db: Session,
        entity_id: str,
        min_correlation: float = 0.5,
        bars: dict[str, list] | None = None
    ) -> list[dict]:
        """
        Analyze relationships for a specific entity.

        Args:
            db: Database session
            entity_id: Entity to analyze
            min_correlation: Minimum correlation threshold
            bars: Preloaded 90-day bars per ticker; loaded here when omitted

        Returns:
            List of related entities with correlation scores
        """
        # Get all other entities
        all_entities = db.scalars(select(Entity).where(
            Entity.entity_id != entity_id,
            Entity.entity_type == 'company'
        )).all()

        if bars is None:
            bars = self._load_bars(db, self._company_ids(db) | {entity_id}, 90)

        relationships = []
        entity_bars = bars.get(entity_id, [])

        for other_entity in all_entities:
            correlation = self._correlate(entity_bars, bars.get(other_entity.entity_id, []))

            if correlation is not None and abs(correlation) >= min_correlation:
                relationships.append({
                    'entity_id': other_entity.entity_id,
                    'entity_name': other_entity.entity_name,
                    'correlation': correlation,
                    'relationship_type': 'positive' if correlation > 0 else 'negative',
                    'recent_correlation': self._recent_correlation(
                        entity_bars, bars[other_entity.entity_id]
                    ),
                })

        # Sort by absolute correlation
        relationships.sort(key=lambda x: abs(x['correlation']), reverse=True)

        return relationships

    @staticmethod
    def _company_ids(db: Session) -> set[str]:
        """IDs of all companies, i.e. everything that can be correlated."""
        return set(db.scalars(select(Entity.entity_id).where(Entity.entity_type == 'company')))

    def update_entity_relationships(
        self, entity_id: str, bars: dict[str, list] | None = None
    ) -> int:
        """
        Update entity relationship records in database.

        Args:
            entity_id: Entity to update relationships for
            bars: Preloaded 90-day bars per ticker; loaded here when omitted

        Returns:
            Number of relationships updated
        """
        from src.models.database import get_scoped_session

        with get_scoped_session() as db:
            logger.info(f"Updating relationships for {entity_id}")
            if bars is None:
                bars = self._load_bars(db, self._company_ids(db) | {entity_id}, 90)

            relationships = self.analyze_entity_relationships(
                db, entity_id, min_correlation=0.4, bars=bars
            )

            # Replace this entity's existing correlation relationships (other
            # relationship types, e.g. supply chain, are left alone). Those to a
            # company whose prices could not be loaded stay for a while: nothing
            # was compared, so nothing speaks against them.
            db.execute(delete(EntityRelationship).where(
                EntityRelationship.entity_from == entity_id,
                EntityRelationship.relationship_type == 'correlation',
                or_(
                    EntityRelationship.entity_to.in_([ticker for ticker, closes in bars.items() if closes]),
                    EntityRelationship.created_at < datetime.now(UTC) - KEEP_UNCHECKED,
                ),
            ))

            # Create new relationships
            relationship_objects = []
            for rel in relationships[:20]:  # Top 20 correlations
                relationship = EntityRelationship(
                    entity_from=entity_id,
                    entity_to=rel['entity_id'],
                    relationship_type='correlation',
                    strength=abs(rel['correlation']),
                    # The model has no direction column; it lives in metadata
                    metadata_={
                        'lookback_days': 90,
                        'direction': 'positive' if rel['correlation'] > 0 else 'negative',
                        'recent_correlation': rel['recent_correlation'],
                    },
                    created_at=datetime.now(UTC)
                )
                relationship_objects.append(relationship)

            # Bulk save
            if relationship_objects:
                db.bulk_save_objects(relationship_objects)

            logger.info(f"Updated {len(relationship_objects)} relationships for {entity_id}")

            return len(relationship_objects)

    def detect_correlation_anomalies(
        self,
        db: Session,
        entity_1: str,
        entity_2: str,
        window_days: int = 30
    ) -> dict:
        """
        Detect unusual correlation patterns.

        Args:
            db: Database session
            entity_1: First entity
            entity_2: Second entity
            window_days: Rolling window for anomaly detection

        Returns:
            Anomaly detection results
        """
        # Calculate correlation over different timeframes
        corr_30d = self.calculate_price_correlation(db, entity_1, entity_2, 30)
        corr_90d = self.calculate_price_correlation(db, entity_1, entity_2, 90)
        corr_180d = self.calculate_price_correlation(db, entity_1, entity_2, 180)

        if None in [corr_30d, corr_90d, corr_180d]:
            return {
                'anomaly_detected': False,
                'reason': 'insufficient_data'
            }

        # Check for correlation breakdown
        corr_change_30_90 = abs(corr_30d - corr_90d)
        corr_change_90_180 = abs(corr_90d - corr_180d)

        # Threshold: change > 0.3 is anomalous
        if corr_change_30_90 > 0.3 or corr_change_90_180 > 0.3:
            return {
                'anomaly_detected': True,
                'type': 'correlation_breakdown',
                'corr_30d': corr_30d,
                'corr_90d': corr_90d,
                'corr_180d': corr_180d,
                'change_30_90': corr_change_30_90,
                'change_90_180': corr_change_90_180,
                'severity': 'high' if max(corr_change_30_90, corr_change_90_180) > 0.5 else 'medium'
            }

        return {
            'anomaly_detected': False,
            'corr_30d': corr_30d,
            'corr_90d': corr_90d,
            'corr_180d': corr_180d
        }

    def process_batch(self, limit: int = 10) -> dict:
        """
        Process batch of entities for correlation analysis.

        Args:
            limit: Maximum number of entities to process

        Returns:
            Statistics dictionary
        """
        from src.models.database import get_scoped_session

        with get_scoped_session() as db:
            companies = most_mentioned_companies(db, max(limit, MAX_COMPARED_COMPANIES))
        top_entities = companies[:limit]

        logger.info(f"Analyzing correlations for {len(top_entities)} entities")

        # Downloaded once for the whole batch, and with no transaction open
        bars = self._download_bars(companies)
        if top_entities and not bars:
            logger.warning("No prices available - correlations cannot be calculated")

        stats = {
            'entities_processed': 0,
            'total_relationships': 0,
            'avg_relationships_per_entity': 0.0,
            'errors': 0
        }

        # Each entity gets its own scoped session via update_entity_relationships
        for entity_id in top_entities:
            # Without prices there is nothing to compare, and updating would
            # delete what was found before.
            if not bars.get(entity_id):
                continue
            try:
                stats['total_relationships'] += self.update_entity_relationships(entity_id, bars)
                stats['entities_processed'] += 1
            except Exception as e:
                stats['errors'] += 1
                logger.error(f"Error analyzing correlations for {entity_id}: {e}")

        if stats['entities_processed']:
            stats['avg_relationships_per_entity'] = (
                stats['total_relationships'] / stats['entities_processed']
            )

        logger.info(f"Correlation analysis complete. Stats: {stats}")
        return stats

    def get_statistics(self) -> dict:
        """Get correlation analysis statistics."""
        from src.models.database import get_scoped_session

        with get_scoped_session() as db:
            total_relationships = db.scalar(select(func.count()).select_from(EntityRelationship).where(
                EntityRelationship.relationship_type == 'correlation'
            ))

            if total_relationships == 0:
                return {
                    'total_relationships': 0,
                    'avg_strength': 0.0,
                    'positive_count': 0,
                    'negative_count': 0
                }

            # Average correlation strength
            avg_strength = db.scalar(select(
                func.avg(EntityRelationship.strength)
            ).where(
                EntityRelationship.relationship_type == 'correlation'
            )) or 0.0

            # Positive/negative counts
            positive = db.scalar(select(func.count()).select_from(EntityRelationship).where(
                EntityRelationship.relationship_type == 'correlation',
                EntityRelationship.metadata_['direction'].astext == 'positive'
            ))

            negative = db.scalar(select(func.count()).select_from(EntityRelationship).where(
                EntityRelationship.relationship_type == 'correlation',
                EntityRelationship.metadata_['direction'].astext == 'negative'
            ))

            return {
                'total_relationships': total_relationships,
                'avg_strength': float(avg_strength),
                'positive_count': positive,
                'negative_count': negative
            }
