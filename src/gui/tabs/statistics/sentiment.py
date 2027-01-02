"""Statistics tab: sentiment per entity."""

import json
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import SENTIMENT_THRESHOLD, ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.services.entity_queries import stands_for_something
from src.utils.cache import cached_query

# Seconds the sentiment per entity is reused; the tab refreshes every 30
_SENTIMENT_TTL = 30



# Shared helpers

def _parse_sentiment_overall(sentiment_value):
    """Extract the 'overall' score from a sentiment dict/JSON string, or None."""
    if not sentiment_value:
        return None
    try:
        parsed = sentiment_value if isinstance(sentiment_value, dict) else json.loads(sentiment_value)
        if 'overall' in parsed:
            return parsed['overall']
    except (TypeError, ValueError):
        pass
    return None


def _classify_sentiment(score: float) -> str:
    """Classify a sentiment score as 'positive', 'negative' or 'neutral'."""
    if score > SENTIMENT_THRESHOLD:
        return "positive"
    if score < -SENTIMENT_THRESHOLD:
        return "negative"
    return "neutral"


def _sentiment_bucket_counts(score) -> tuple:
    """COUNT(*) FILTER columns for (positive, neutral, negative) scores."""
    return (
        func.count().filter(score > SENTIMENT_THRESHOLD),
        func.count().filter(score.between(-SENTIMENT_THRESHOLD, SENTIMENT_THRESHOLD)),
        func.count().filter(score < -SENTIMENT_THRESHOLD),
    )


def _query_entity_sentiment_stats(db: Session, start_date, end_date) -> dict:
    """Per-entity sentiment stats in range, aggregated by the database.

    Returns:
        Dict entity_name -> {symbol, positive, neutral, negative, total, avg}, in name
        order so that ties rank the same on every refresh.
    """
    score = sentiment_overall_sql()
    positive, neutral, negative = _sentiment_bucket_counts(score)
    stmt = select(
        Entity.entity_name,
        func.min(Entity.entity_id).label("symbol"),
        positive.label("positive"),
        neutral.label("neutral"),
        negative.label("negative"),
        func.count(score).label("total"),
        func.coalesce(func.avg(score), 0.0).label("avg"),
    ).join(
        NewsEntityMapping, Entity.entity_id == NewsEntityMapping.entity_id
    ).join(
        ProcessedNews, NewsEntityMapping.news_id == ProcessedNews.news_id
    ).where(
        ProcessedNews.sentiment.isnot(None), stands_for_something()
    )
    if start_date or end_date:
        stmt = stmt.join(RawNews, RawNews.news_id == ProcessedNews.news_id)
    if start_date:
        stmt = stmt.where(RawNews.fetched_at >= start_date)
    if end_date:
        stmt = stmt.where(RawNews.fetched_at <= end_date)
    rows = db.execute(stmt.group_by(Entity.entity_name).order_by(Entity.entity_name)).all()
    return {
        row.entity_name: {
            "symbol": row.symbol,
            "positive": row.positive,
            "neutral": row.neutral,
            "negative": row.negative,
            "total": row.total,
            "avg": float(row.avg),
        }
        for row in rows
    }


@cached_query(key_prefix="statistics:entity_sentiment", ttl=_SENTIMENT_TTL)
def _cached_entity_sentiment(engine, start: str | None, end: str | None) -> dict:
    with Session(engine) as db:
        return _query_entity_sentiment_stats(
            db, start and datetime.fromisoformat(start), end and datetime.fromisoformat(end),
        )


def _cache_window(start_date, end_date) -> tuple[str | None, str | None]:
    """The date range in whole minutes, as text for a cache key.

    A window such as "the last 24 hours" moves with every call. Widened to the
    minute, the calls of one refresh ask for the same window.
    """
    if start_date:
        start_date = start_date.replace(second=0, microsecond=0)
    if end_date and (end_date.second or end_date.microsecond):
        end_date = end_date.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return start_date and start_date.isoformat(), end_date and end_date.isoformat()


def _entity_sentiment_stats(engine, start_date, end_date) -> dict:
    """_query_entity_sentiment_stats(), shared by the three views that show it on each refresh."""
    return _cached_entity_sentiment(engine, *_cache_window(start_date, end_date))
