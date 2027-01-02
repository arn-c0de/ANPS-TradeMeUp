"""Statistics tab: key figures."""

import logging
from datetime import UTC, datetime, timedelta

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.gui.components import metric_card
from src.gui.error_handling import handle_db_errors
from src.gui.utils.icons import icon_text
from src.gui.utils.key_figures import FEW_RESULTS
from src.gui.utils.price_format import percent_change
from src.models.analysis import FactVerification, ImpactScore, SurpriseScore
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation
from src.services.entity_queries import stands_for_something
from src.services.outcome_queries import followed_position
from src.utils.cache import cached_query

from .sentiment import _cache_window
from .utils import _parse_date_range

logger = logging.getLogger(__name__)


# Seconds the totals of the metric cards are reused. Without a date filter each
# one counts its whole table. What came in since shows in the 1h and 24h numbers.
_TOTALS_TTL = 60



# Overview metrics

def _count_in_range(db: Session, count_column, timestamp_column, start_date, end_date) -> int:
    """Count rows of one column, optionally restricted to a timestamp range."""
    stmt = select(func.count(count_column))
    if start_date:
        stmt = stmt.where(timestamp_column >= start_date)
    if end_date:
        stmt = stmt.where(timestamp_column <= end_date)
    return db.scalar(stmt) or 0


def _recent_counts(db: Session, timestamp_column, hour_ago, day_ago) -> tuple:
    """Rows newer than (1h, 24h), in one scan of the last day only."""
    row = db.execute(select(
        func.count().filter(timestamp_column >= hour_ago),
        func.count(),
    ).where(timestamp_column >= day_ago)).one()
    return row[0], row[1]


def _count_unique_mentioned_entities(db: Session, start_date=None, end_date=None) -> int:
    """Count distinct entities mentioned in news within the given range."""
    stmt = select(func.count(func.distinct(NewsEntityMapping.entity_id))).where(stands_for_something())
    # news_id is a NOT NULL foreign key, so the join only matters for the dates
    if start_date or end_date:
        stmt = stmt.join(RawNews, NewsEntityMapping.news_id == RawNews.news_id)
    if start_date:
        stmt = stmt.where(RawNews.fetched_at >= start_date)
    if end_date:
        stmt = stmt.where(RawNews.fetched_at <= end_date)
    return db.scalar(stmt) or 0


# Metric key -> (column to count, timestamp column the filters apply to)
_COUNTED_METRICS = {
    "news": (RawNews.news_id, RawNews.fetched_at),
    "processed": (ProcessedNews.news_id, ProcessedNews.processing_timestamp),
    "entities": (Entity.entity_id, Entity.created_at),
    "predictions": (Prediction.prediction_id, Prediction.created_at),
    "impacts": (ImpactScore.score_id, ImpactScore.created_at),
    "surprises": (SurpriseScore.surprise_id, SurpriseScore.created_at),
    "fact_checks": (FactVerification.verification_id, FactVerification.verified_at),
    "simulations": (TradingSimulation.simulation_id, TradingSimulation.created_at),
}


@cached_query(key_prefix="statistics:totals", ttl=_TOTALS_TTL)
def _cached_totals(engine, start: str | None, end: str | None) -> dict:
    """Totals of the metric cards and the prediction performance in the date range."""
    start_date = start and datetime.fromisoformat(start)
    end_date = end and datetime.fromisoformat(end)
    with Session(engine) as db:
        totals = {
            key: _count_in_range(db, count_column, timestamp_column, start_date, end_date)
            for key, (count_column, timestamp_column) in _COUNTED_METRICS.items()
        }
        totals["unique_entities"] = _count_unique_mentioned_entities(db, start_date, end_date)
        avg_return_pct, tracked_count, gained = _prediction_performance(db, start_date, end_date)
    return {"totals": totals, "avg_return_pct": float(avg_return_pct), "tracked_count": tracked_count,
            "gained": gained}


def _collect_recent_counts(db: Session, hour_ago, day_ago) -> tuple:
    """Dicts (recent_1h, recent_24h) of the metric cards.

    They always describe recent activity, whatever the date filter.
    """
    recent_1h, recent_24h = {}, {}
    for key, (_, timestamp_column) in _COUNTED_METRICS.items():
        recent_1h[key], recent_24h[key] = _recent_counts(db, timestamp_column, hour_ago, day_ago)
    recent_1h["unique_entities"] = _count_unique_mentioned_entities(db, hour_ago)
    recent_24h["unique_entities"] = _count_unique_mentioned_entities(db, day_ago)
    return recent_1h, recent_24h


def _prediction_performance(db: Session, start_date, end_date) -> tuple:
    """Average return (%) of following the predicted direction.

    A "down" call earns what the price lost, and a "flat" call takes no
    position. Averaging the raw market move showed two correct short calls as
    a loss. The return over the horizon counts once it is known; until then
    the return so far. Returns are stored as percentages (-17.03 = -17.03%);
    zero returns mean "no market data" and are left out.

    Returns:
        Tuple of (average_return_pct, tracked_count, number of calls with a gain).
    """
    market_return = func.coalesce(PredictionOutcome.horizon_return, PredictionOutcome.actual_return)
    position = followed_position()
    stmt = select(
        func.avg(market_return * position),
        func.count(),
        func.count().filter(market_return * position > 0),
    ).join(
        Prediction, PredictionOutcome.prediction_id == Prediction.prediction_id
    ).where(
        func.abs(market_return) > 0.001, position.is_not(None),
        # Ensembles repeat the predictions they are made of
        Prediction.model_version != ENSEMBLE_MODEL_VERSION,
    )
    if start_date:
        stmt = stmt.where(Prediction.created_at >= start_date)
    if end_date:
        stmt = stmt.where(Prediction.created_at <= end_date)

    average, tracked_count, gained = db.execute(stmt).one()
    return average or 0.0, tracked_count, gained


def _build_metrics_row(totals: dict, recent_1h: dict, recent_24h: dict,
                       avg_return_pct: float, tracked_count: int, gained: int | None = None) -> html.Div:
    """Assemble the overview metric cards into a responsive row."""
    if tracked_count > 0:
        revenue_value, revenue_class = percent_change(avg_return_pct)
        if tracked_count < FEW_RESULTS:
            # A handful of calls, often on one day, says nothing about the model
            revenue_class = "text-muted"
        revenue_meta_left = f"{tracked_count} predictions" + (", too few to judge" if tracked_count < FEW_RESULTS else "")
        revenue_meta_right = None if gained is None else f"{gained / tracked_count:.0%} with a gain"
    else:
        revenue_value = "—"
        revenue_meta_left = "0 tracked"
        revenue_meta_right = "No data yet"
        revenue_class = "text-secondary"

    count_cards = [
        # (icon, label, key into totals/recent dicts)
        ("newspaper", "Articles", "news"),
        ("brain", "Analyzed", "processed"),
        ("building-2", "Entities Created", "entities"),
        ("search", "Tracked in News", "unique_entities"),
        ("sparkles", "Predictions", "predictions"),
        ("zap", "Impacts", "impacts"),
        ("target", "Surprises", "surprises"),
        ("shield-check", "Fact Checks", "fact_checks"),
        ("flask-conical", "Simulations", "simulations"),
    ]
    cards = [
        metric_card(icon_name, label, f"{totals[key]:,}",
                    meta_left=f"+{recent_1h[key]} 1h", meta_right=f"+{recent_24h[key]} 24h")
        for icon_name, label, key in count_cards
    ]
    cards.append(metric_card("coins", "Average return", revenue_value, revenue_class,
                             revenue_meta_left, revenue_meta_right))
    return html.Div(cards, className="metric-grid")


@handle_db_errors(default_message="Unable to load statistics", show_details=False)
def get_statistics_metrics(engine, date_range=None, granularity="all"):
    """Get overall statistics with optional date filtering.

    Args:
        engine: Database engine
        date_range: Tuple of (start_date, end_date) or None for all time
        granularity: Time granularity ('minutes', 'days', 'weeks', 'months',
            'years', 'all'); currently unused but kept for API compatibility
    """
    try:
        now = datetime.now(UTC)
        hour_ago = now - timedelta(hours=1)
        day_ago = now - timedelta(hours=24)
        start_date, end_date = _parse_date_range(date_range)

        kept = _cached_totals(engine, *_cache_window(start_date, end_date))
        with Session(engine) as db:
            recent_1h, recent_24h = _collect_recent_counts(db, hour_ago, day_ago)

        return _build_metrics_row(
            kept["totals"], recent_1h, recent_24h, kept["avg_return_pct"], kept["tracked_count"],
            kept.get("gained"),
        )
    except Exception as e:
        logger.error(f"Error loading statistics: {e}", exc_info=True)
        return dbc.Row([
            dbc.Col([
                html.Div([
                    html.P(icon_text("triangle-alert", "Unable to load statistics"), className="text-warning mb-2"),
                    html.Small("Details are in the server log", className="text-muted")
                ], className="text-center")
            ], width=12)
        ])
