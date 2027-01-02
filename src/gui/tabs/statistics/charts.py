"""Statistics tab: data of the charts."""

import logging
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from src.gui.utils.plot_theme import message_figure
from src.gui.utils.time_format import local_time, sum_by_local_time
from src.models.analysis import ImpactScore
from src.models.data_quality import DataQualityScore
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews

from .figures import (
    entity_sentiment_figure,
    event_figure,
    impact_figure,
    is_short_period,
    news_volume_figure,
    quality_figure,
    sentiment_figure,
)
from .sentiment import _entity_sentiment_stats, _sentiment_bucket_counts
from .utils import LOAD_FAILED, _parse_date_range

logger = logging.getLogger(__name__)


# Bars in the quality histogram; scores are 0-1, so each spans 0.05.
QUALITY_BINS = 20




# Distribution charts

def get_event_distribution_chart(engine, date_range=None):
    """Get event type distribution chart"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        with Session(engine) as db:
            stmt = select(
                ProcessedNews.event_type,
                func.count(ProcessedNews.news_id).label('count')
            ).group_by(ProcessedNews.event_type)

            if start_date:
                stmt = stmt.where(ProcessedNews.processing_timestamp >= start_date)
            if end_date:
                stmt = stmt.where(ProcessedNews.processing_timestamp <= end_date)

            event_data = db.execute(stmt).all()

        if not event_data:
            return message_figure("No events classified yet")

        return event_figure([tuple(row) for row in event_data])
    except Exception as e:
        logger.error("Error loading event distribution: %s", e, exc_info=True)
        return message_figure(LOAD_FAILED)


def get_quality_distribution_chart(engine, date_range=None):
    """Get quality distribution chart"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        with Session(engine) as db:
            # Bin in SQL: the browser used to receive every single score.
            # The top bin includes its upper edge, hence LEAST().
            bin_index = func.least(
                func.floor(DataQualityScore.quality_score * QUALITY_BINS), QUALITY_BINS - 1
            )
            stmt = select(bin_index.label('bin'), func.count()).where(
                DataQualityScore.quality_score.isnot(None)
            ).group_by('bin').order_by('bin')
            if start_date:
                stmt = stmt.where(DataQualityScore.created_at >= start_date)
            if end_date:
                stmt = stmt.where(DataQualityScore.created_at <= end_date)
            quality_data = db.execute(stmt).all()

        if not quality_data:
            return message_figure("No quality scores yet")

        return quality_figure([tuple(row) for row in quality_data], QUALITY_BINS)
    except Exception as e:
        logger.error("Error loading quality distribution: %s", e, exc_info=True)
        return message_figure(LOAD_FAILED)


def get_sentiment_distribution_chart(engine, date_range=None):
    """Get sentiment distribution chart"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        with Session(engine) as db:
            score = sentiment_overall_sql()
            stmt = select(
                func.count(), func.count(score), *_sentiment_bucket_counts(score)
            ).where(ProcessedNews.sentiment.isnot(None))
            if start_date:
                stmt = stmt.where(ProcessedNews.processing_timestamp >= start_date)
            if end_date:
                stmt = stmt.where(ProcessedNews.processing_timestamp <= end_date)
            analyzed, scored, positive, neutral, negative = db.execute(stmt).one()

        if not analyzed:
            return message_figure("No sentiment data yet<br>Run content analysis")

        if not scored:
            return message_figure("No valid sentiment scores", hide_axes=False)

        return sentiment_figure(positive, neutral, negative)
    except Exception as e:
        logger.error("Error loading sentiment distribution: %s", e, exc_info=True)
        return message_figure(LOAD_FAILED)


def get_impact_distribution_chart(engine, date_range=None):
    """Get impact score distribution chart"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        with Session(engine) as db:
            stmt = select(
                func.count(),
                func.count().filter(ImpactScore.impact_score < 0.4),
                func.count().filter(
                    ImpactScore.impact_score >= 0.4, ImpactScore.impact_score < 0.7
                ),
                func.count().filter(ImpactScore.impact_score >= 0.7),
            )
            if start_date:
                stmt = stmt.where(ImpactScore.created_at >= start_date)
            if end_date:
                stmt = stmt.where(ImpactScore.created_at <= end_date)
            total, low, medium, high = db.execute(stmt).one()

        if not total:
            return message_figure("No impact scores yet<br>Run impact analysis")

        return impact_figure(low, medium, high)
    except Exception as e:
        logger.error("Error loading impact distribution: %s", e, exc_info=True)
        return message_figure(LOAD_FAILED)


def _sentiment_window_start(timeframe: str):
    """Translate a timeframe label ('7d'/'30d'/'90d') into a start datetime."""
    days = {"7d": 7, "30d": 30, "90d": 90}.get(timeframe)
    if days is None:
        return None
    return datetime.now(UTC) - timedelta(days=days)


def _average_sentiment_per_entity(entity_stats: dict) -> list:
    """Per-entity averages for the chart, sorted descending."""
    names = Counter(stats['name'] for stats in entity_stats.values())
    averages = [
        {'entity': stats['name'] if names[stats['name']] == 1 else f"{stats['name']} ({entity_id})", 'avg_sentiment': round(stats['avg'], 6), 'count': stats['total']}
        for entity_id, stats in entity_stats.items()
        if stats['total'] > 0
    ]
    # The database sums floats in any order: without rounding and a tie-break, the
    # same data gives a different chart on every refresh
    averages.sort(key=lambda item: (-item['avg_sentiment'], item['entity']))
    return averages


def get_entity_sentiment_chart(engine, date_range=None, timeframe="30d"):
    """Get entity sentiment analysis chart over time"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        if not start_date and not end_date:
            # Fall back to the timeframe when no explicit range is set
            start_date = _sentiment_window_start(timeframe)

        entity_sentiments = _entity_sentiment_stats(engine, start_date, end_date)

        if not entity_sentiments:
            return message_figure(
                "No sentiment data available<br>Run content analysis to see entity sentiments"
            )

        return entity_sentiment_figure(_average_sentiment_per_entity(entity_sentiments))
    except Exception as e:
        logger.error(f"Error creating entity sentiment chart: {e}", exc_info=True)
        return message_figure(LOAD_FAILED)


# News volume chart

def get_news_volume_chart(engine, date_range=None):
    """Get news volume over time chart"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        hourly = is_short_period(start_date, end_date)
        # text(): as bound parameters, SELECT and GROUP BY would differ for PostgreSQL
        bucket = func.date_trunc(text("'hour'"), RawNews.fetched_at)
        with Session(engine) as db:
            stmt = select(
                bucket.label('bucket'),
                func.count(RawNews.news_id).label('count')
            ).where(
                RawNews.fetched_at.isnot(None)
            )
            if start_date:
                stmt = stmt.where(RawNews.fetched_at >= start_date)
            if end_date:
                stmt = stmt.where(RawNews.fetched_at <= end_date)

            volume_data = db.execute(stmt.group_by(bucket).order_by(bucket)).all()

        if not volume_data:
            return message_figure("No data available yet<br>Run the pipeline to ingest news")

        return news_volume_figure(sum_by_local_time(volume_data, hourly=hourly), hourly,
                                  today=local_time(datetime.now(UTC)).date())
    except Exception as e:
        logger.error(f"Error creating news volume chart: {e}", exc_info=True)
        return message_figure(LOAD_FAILED)
