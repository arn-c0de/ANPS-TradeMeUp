"""
Statistics Tab - Data Retrieval Functions

All data retrieval functions for the statistics tab.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import dash_bootstrap_components as dbc
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import html
from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import Session

from src.gui.components import metric_card
from src.gui.error_handling import handle_db_errors
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.plot_theme import ACCENT, apply_dark_theme, message_figure
from src.models.analysis import FactVerification, ImpactScore, SurpriseScore
from src.models.data_quality import DataQualityScore
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation
from src.utils.urls import public_web_link

from .utils import _parse_date_range

logger = logging.getLogger(__name__)

# Sentiment scores above/below +/- this threshold count as positive/negative.
SENTIMENT_THRESHOLD = 0.3

# Bars in the quality histogram; scores are 0-1, so each spans 0.05.
QUALITY_BINS = 20


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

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
        Dict entity_name -> {positive, neutral, negative, total, avg}, in name
        order so that ties rank the same on every refresh.
    """
    score = sentiment_overall_sql()
    positive, neutral, negative = _sentiment_bucket_counts(score)
    stmt = select(
        Entity.entity_name,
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
        ProcessedNews.sentiment.isnot(None)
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
            "positive": row.positive,
            "neutral": row.neutral,
            "negative": row.negative,
            "total": row.total,
            "avg": row.avg,
        }
        for row in rows
    }


# ---------------------------------------------------------------------------
# Overview metrics
# ---------------------------------------------------------------------------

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
    stmt = select(func.count(func.distinct(NewsEntityMapping.entity_id)))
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


def _collect_counts(db: Session, start_date, end_date, hour_ago, day_ago) -> tuple:
    """Collect the metric card numbers.

    Returns:
        Tuple of dicts (totals, recent_1h, recent_24h). Only the totals honour
        the date filter; the increments always describe recent activity.
    """
    totals, recent_1h, recent_24h = {}, {}, {}
    for key, (count_column, timestamp_column) in _COUNTED_METRICS.items():
        totals[key] = _count_in_range(db, count_column, timestamp_column, start_date, end_date)
        recent_1h[key], recent_24h[key] = _recent_counts(db, timestamp_column, hour_ago, day_ago)

    totals["unique_entities"] = _count_unique_mentioned_entities(db, start_date, end_date)
    recent_1h["unique_entities"] = _count_unique_mentioned_entities(db, hour_ago)
    recent_24h["unique_entities"] = _count_unique_mentioned_entities(db, day_ago)
    return totals, recent_1h, recent_24h


def _prediction_performance(db: Session, start_date, end_date) -> tuple:
    """Average actual return (%) across tracked prediction outcomes.

    actual_return is already stored as a percentage (-17.03 = -17.03%);
    zero returns mean "no market data" and are left out.

    Returns:
        Tuple of (average_return_pct, tracked_count).
    """
    stmt = select(
        func.avg(PredictionOutcome.actual_return),
        func.count(),
    ).where(func.abs(PredictionOutcome.actual_return) > 0.001)
    if start_date or end_date:
        stmt = stmt.join(Prediction, PredictionOutcome.prediction_id == Prediction.prediction_id)
    if start_date:
        stmt = stmt.where(Prediction.created_at >= start_date)
    if end_date:
        stmt = stmt.where(Prediction.created_at <= end_date)

    average, tracked_count = db.execute(stmt).one()
    return average or 0.0, tracked_count


def _build_metrics_row(totals: dict, recent_1h: dict, recent_24h: dict,
                       avg_return_pct: float, tracked_count: int) -> html.Div:
    """Assemble the overview metric cards into a responsive row."""
    if tracked_count > 0:
        sign = "+" if avg_return_pct >= 0 else ""
        revenue_value = f"{sign}{avg_return_pct:.2f}%"
        revenue_meta_left = f"{tracked_count} tracked"
        revenue_meta_right = "Performance"
        if avg_return_pct > 0:
            revenue_class = "text-success"
        elif avg_return_pct < 0:
            revenue_class = "text-danger"
        else:
            revenue_class = "text-secondary"
    else:
        revenue_value = "—"
        revenue_meta_left = "0 tracked"
        revenue_meta_right = "No data yet"
        revenue_class = "text-secondary"

    count_cards = [
        # (icon, label, key into totals/recent dicts)
        ("newspaper", "Articles", "news"),
        ("brain", "LLM", "processed"),
        ("building-2", "Entities Created", "entities"),
        ("search", "Tracked in News", "unique_entities"),
        ("sparkles", "Predictions", "predictions"),
        ("zap", "Impacts", "impacts"),
        ("target", "Surprises", "surprises"),
        ("shield-check", "Fact Checks", "fact_checks"),
        ("flask-conical", "Simulations", "simulations"),
    ]
    columns = [
        dbc.Col(
            metric_card(icon_name, label, f"{totals[key]:,}",
                        meta_left=f"+{recent_1h[key]} 1h", meta_right=f"+{recent_24h[key]} 24h"),
            xs=6, sm=4, lg=True
        )
        for icon_name, label, key in count_cards
    ]
    columns.append(
        dbc.Col(
            metric_card("coins", "Revenue", revenue_value, revenue_class,
                         revenue_meta_left, revenue_meta_right),
            xs=6, sm=4, lg=True
        )
    )
    return html.Div([dbc.Row(columns, className="g-2")])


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

        with Session(engine) as db:
            totals, recent_1h, recent_24h = _collect_counts(
                db, start_date, end_date, hour_ago, day_ago
            )
            avg_return_pct, tracked_count = _prediction_performance(db, start_date, end_date)

        return _build_metrics_row(totals, recent_1h, recent_24h, avg_return_pct, tracked_count)
    except Exception as e:
        logger.error(f"Error loading statistics: {e}", exc_info=True)
        return dbc.Row([
            dbc.Col([
                html.Div([
                    html.P(icon_text("triangle-alert", "Unable to load statistics"), className="text-warning mb-2"),
                    html.Small(f"Error: {str(e)}", className="text-muted")
                ], className="text-center")
            ], width=12)
        ])


# ---------------------------------------------------------------------------
# Distribution charts
# ---------------------------------------------------------------------------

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

        event_df = pd.DataFrame(event_data, columns=['event_type', 'count'])
        fig = px.bar(
            event_df, x='event_type', y='count',
            color_discrete_sequence=[ACCENT]
        )
        apply_dark_theme(
            fig,
            showlegend=False,
            xaxis_title="Event Type",
            yaxis_title="Count"
        )
        return fig
    except Exception:
        return message_figure("No data available yet<br>Run the pipeline to see event distribution")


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

        fig = px.bar(
            x=[(bin_index + 0.5) / QUALITY_BINS for bin_index, _ in quality_data],
            y=[count for _, count in quality_data],
            color_discrete_sequence=[ACCENT]
        )
        fig.update_traces(width=1 / QUALITY_BINS)
        apply_dark_theme(
            fig,
            xaxis_title="Quality Score",
            yaxis_title="Count"
        )
        return fig
    except Exception:
        return message_figure("No data available yet<br>Run the pipeline to see quality distribution")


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

        fig = px.pie(
            names=['Positive', 'Neutral', 'Negative'],
            values=[positive, neutral, negative],
            color=['Positive', 'Neutral', 'Negative'],
            color_discrete_map={'Positive': '#35c48a', 'Neutral': '#66728a', 'Negative': '#f26d78'},
            hole=0.6
        )
        apply_dark_theme(
            fig,
            margin=dict(l=20, r=20, t=20, b=20),
            autosize=True,
            height=None
        )
        return fig
    except Exception as e:
        return message_figure(f"Error: {str(e)[:30]}", size=12, hide_axes=False)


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

        fig = px.bar(
            x=['Low (<0.4)', 'Medium (0.4-0.7)', 'High (≥0.7)'],
            y=[low, medium, high],
            color=['Low', 'Medium', 'High'],
            color_discrete_sequence=['#66728a', '#e5b04a', '#f26d78']
        )
        apply_dark_theme(
            fig,
            showlegend=False,
            xaxis_title="Impact Level",
            yaxis_title="Count",
            margin=dict(l=40, r=20, t=20, b=40),
            autosize=True,
            height=None
        )
        fig.update_xaxes(automargin=True)
        fig.update_yaxes(automargin=True)
        return fig
    except Exception as e:
        return message_figure(f"Error: {str(e)[:30]}", size=12, hide_axes=False)


# ---------------------------------------------------------------------------
# Entity lists and charts
# ---------------------------------------------------------------------------

def get_top_entities_list(engine, date_range=None):
    """Get top entities by mentions"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        with Session(engine) as db:
            stmt = select(
                Entity.entity_name,
                Entity.entity_id,
                func.count(NewsEntityMapping.mapping_id).label('mentions')
            ).join(
                NewsEntityMapping,
                Entity.entity_id == NewsEntityMapping.entity_id
            ).join(
                RawNews,
                NewsEntityMapping.news_id == RawNews.news_id
            )

            if start_date:
                stmt = stmt.where(RawNews.fetched_at >= start_date)
            if end_date:
                stmt = stmt.where(RawNews.fetched_at <= end_date)

            top_entities = db.execute(stmt.group_by(
                Entity.entity_name,
                Entity.entity_id
            ).order_by(
                func.count(NewsEntityMapping.mapping_id).desc()
            ).limit(10)).all()

        if not top_entities:
            return html.P("No entities tracked yet", className="text-muted")

        rows = []
        for i, (name, entity_id, mentions) in enumerate(top_entities, 1):
            rows.append(
                html.Div([
                    html.Span(i, className="text-muted small me-2"),
                    dbc.Button(
                        name,
                        id={"type": "entity-detail-btn", "index": name},
                        color="link",
                        className="text-light p-0 text-start",
                        style={"textDecoration": "none", "flex": "1", "justifyContent": "flex-start"}
                    ),
                    html.Small(f" ({entity_id})" if entity_id else "", className="text-muted ms-1"),
                    dbc.Badge(f"{mentions}", color="info", className="ms-2")
                ], className="d-flex align-items-center py-1 border-bottom")
            )

        return html.Div(rows)
    except Exception as e:
        return html.P(f"Error loading entities: {str(e)[:50]}", className="text-danger")


def _sentiment_window_start(timeframe: str):
    """Translate a timeframe label ('7d'/'30d'/'90d') into a start datetime."""
    days = {"7d": 7, "30d": 30, "90d": 90}.get(timeframe)
    if days is None:
        return None
    return datetime.now(UTC) - timedelta(days=days)


def _average_sentiment_per_entity(entity_stats: dict) -> list:
    """Per-entity averages for the chart, sorted descending."""
    averages = [
        {'entity': name, 'avg_sentiment': stats['avg'], 'count': stats['total']}
        for name, stats in entity_stats.items()
        if stats['total'] > 0
    ]
    averages.sort(key=lambda item: item['avg_sentiment'], reverse=True)
    return averages


def _build_entity_sentiment_figure(top_entities: list) -> go.Figure:
    """Build the horizontal bar chart of average sentiment per entity."""
    df_chart = pd.DataFrame(top_entities)
    fig = px.bar(
        df_chart,
        x='avg_sentiment',
        y='entity',
        orientation='h',
        color='avg_sentiment',
        color_continuous_scale=['#f26d78', '#66728a', '#35c48a']
    )
    apply_dark_theme(
        fig,
        xaxis_title="Average Sentiment Score",
        yaxis_title="Entity",
        showlegend=False,
        height=max(260, len(top_entities) * 28),
        margin=dict(l=150, r=40, t=40, b=40)
    )
    return fig


def get_entity_sentiment_chart(engine, date_range=None, timeframe="30d"):
    """Get entity sentiment analysis chart over time"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        if not start_date and not end_date:
            # Fall back to the timeframe when no explicit range is set
            start_date = _sentiment_window_start(timeframe)

        with Session(engine) as db:
            entity_sentiments = _query_entity_sentiment_stats(db, start_date, end_date)

        if not entity_sentiments:
            return message_figure(
                "No sentiment data available<br>Run content analysis to see entity sentiments"
            )

        averages = _average_sentiment_per_entity(entity_sentiments)
        # Take the top 15 entities by average sentiment
        return _build_entity_sentiment_figure(averages[:15])
    except Exception as e:
        logger.error(f"Error creating entity sentiment chart: {e}", exc_info=True)
        return message_figure(f"Error loading chart<br>{str(e)[:50]}", color="red", hide_axes=False)


# ---------------------------------------------------------------------------
# Top positive/negative entities
# ---------------------------------------------------------------------------

def _rank_entity_row(rank: int, name: str, stats: dict, direction: str) -> html.Div:
    """Build one ranked entity row for the top positive/negative lists."""
    if direction == "positive":
        rank_color = "success" if rank <= 3 else "info"
        badge_order = ["positive", "neutral", "negative"]
    else:
        rank_color = "danger" if rank <= 3 else "warning"
        badge_order = ["negative", "neutral", "positive"]
    badge_colors = {"positive": "success", "neutral": "secondary", "negative": "danger"}

    return html.Div([
        html.Div([
            dbc.Badge(f"#{rank}", color=rank_color, className="me-2"),
            dbc.Button(
                name,
                id={"type": "entity-detail-btn", "index": name},
                color="link",
                className="text-light fw-bold p-0 text-start",
                style={"textDecoration": "none"}
            )
        ], className="mb-1"),
        html.Div([
            *[
                dbc.Badge(f"{stats[kind]} {kind.capitalize()}",
                          color=badge_colors[kind], className="me-1")
                for kind in badge_order
            ],
            html.Small(f"Avg {stats['avg']:.2f}", className="text-muted ms-2")
        ])
    ], className="py-2 border-bottom")


def _get_top_entities(engine, direction: str, search_term: str = "", show_all: bool = False,
                      date_range=None, limit: int = 50):
    """Shared implementation behind get_top_positive_entities/get_top_negative_entities.

    Args:
        engine: Database engine
        direction: 'positive' or 'negative'
        search_term: Search filter string
        show_all: Deprecated, kept for compatibility (ignored)
        date_range: Tuple of (start_date, end_date) or None
        limit: Maximum number of entities to return

    Returns:
        Tuple of (component, total_count); when there is no sentiment data at
        all or an error occurs, a bare component is returned instead (kept for
        backward compatibility).
    """
    try:
        start_date, end_date = _parse_date_range(date_range)
        using_default_range = not (start_date or end_date)
        if using_default_range:
            start_date = datetime.now(UTC) - timedelta(days=30)
        range_label = "last 30 days" if using_default_range else "selected range"

        with Session(engine) as db:
            entity_stats = _query_entity_sentiment_stats(db, start_date, end_date)

        if not entity_stats:
            return html.P(f"No sentiment data in {range_label}", className="text-muted")

        if direction == "positive":
            # Best average sentiment first, ties broken by positive count
            ranked = sorted(
                entity_stats.items(),
                key=lambda item: (item[1]['avg'], item[1]['positive']),
                reverse=True
            )
        else:
            # Worst average sentiment first, ties broken by negative count
            ranked = sorted(
                entity_stats.items(),
                key=lambda item: (item[1]['avg'], -item[1]['negative'])
            )

        # Only show entities with at least one matching sentiment
        ranked = [(name, stats) for name, stats in ranked if stats[direction] > 0]

        if search_term:
            search_lower = search_term.lower()
            ranked = [(name, stats) for name, stats in ranked if search_lower in name.lower()]

        total_count = len(ranked)
        ranked = ranked[:limit]

        if search_term and not ranked:
            return html.P(f"No entities found matching '{search_term}'", className="text-muted"), total_count
        if not ranked:
            return html.P(f"No {direction} sentiment entities in {range_label}", className="text-muted"), total_count

        rows = []
        if search_term:
            rows.append(html.Div([
                html.Small(f"Showing {len(ranked)} of {total_count} result(s) for '{search_term}'",
                           className="text-info mb-2")
            ]))
        elif len(ranked) < total_count:
            rows.append(html.Div([
                html.Small(f"Showing {len(ranked)} of {total_count} entities",
                           className="text-info mb-2")
            ]))

        for rank, (name, stats) in enumerate(ranked, 1):
            rows.append(_rank_entity_row(rank, name, stats, direction))

        # Scroll trigger element at the end when there are more entities to load
        if len(ranked) < total_count:
            rows.append(
                html.Div(
                    id=f"{direction}-entities-scroll-sentinel",
                    style={"height": "1px", "visibility": "hidden"}
                )
            )

        return html.Div(rows), total_count
    except Exception as e:
        logger.error(f"Error getting top {direction} entities: {e}", exc_info=True)
        return html.P(f"Error: {str(e)[:50]}", className="text-danger")


def get_top_positive_entities(engine, search_term="", show_all=False, date_range=None, limit=50):
    """Get entities with positive news in selected range, optionally filtered by search

    Args:
        engine: Database engine
        search_term: Search filter string
        show_all: Deprecated, kept for compatibility
        date_range: Tuple of (start_date, end_date) or None
        limit: Maximum number of entities to return

    Returns:
        Tuple of (html.Div with entities, total_count)
    """
    return _get_top_entities(engine, "positive", search_term, show_all, date_range, limit)


def get_top_negative_entities(engine, search_term="", show_all=False, date_range=None, limit=50):
    """Get entities with negative news in selected range, optionally filtered by search

    Args:
        engine: Database engine
        search_term: Search filter string
        show_all: Deprecated, kept for compatibility
        date_range: Tuple of (start_date, end_date) or None
        limit: Maximum number of entities to return

    Returns:
        Tuple of (html.Div with entities, total_count)
    """
    return _get_top_entities(engine, "negative", search_term, show_all, date_range, limit)


# ---------------------------------------------------------------------------
# Entity details table
# ---------------------------------------------------------------------------

def _query_entity_details(db: Session, search_term: str, sort_column, sort_direction,
                          start_date, end_date):
    """Query up to 50 entities with mention/impact aggregates, filtered and sorted.

    Mentions and impacts are aggregated separately and joined afterwards.
    Joining both detail tables in one statement multiplied them: an entity
    with 1,000 mentions and 1,000 impacts produced a million rows to group.
    """
    mention_stmt = select(
        NewsEntityMapping.entity_id,
        func.count().label('mentions')
    ).group_by(NewsEntityMapping.entity_id)
    if start_date or end_date:
        mention_stmt = mention_stmt.join(RawNews, NewsEntityMapping.news_id == RawNews.news_id)

    impact_stmt = select(
        ImpactScore.entity_id,
        func.count().label('impact_count'),
        func.avg(ImpactScore.impact_score).label('avg_impact')
    ).group_by(ImpactScore.entity_id)

    if start_date:
        mention_stmt = mention_stmt.where(RawNews.fetched_at >= start_date)
        impact_stmt = impact_stmt.where(ImpactScore.created_at >= start_date)
    if end_date:
        mention_stmt = mention_stmt.where(RawNews.fetched_at <= end_date)
        impact_stmt = impact_stmt.where(ImpactScore.created_at <= end_date)

    mention_stats = mention_stmt.subquery()
    impact_stats = impact_stmt.subquery()
    mentions = func.coalesce(mention_stats.c.mentions, 0)
    impact_count = func.coalesce(impact_stats.c.impact_count, 0)

    # A date filter only keeps entities mentioned within the range
    stmt = select(
        Entity.entity_name,
        Entity.entity_id,
        Entity.entity_type,
        Entity.metadata_,
        mentions.label('mentions'),
        impact_count.label('impact_count'),
        impact_stats.c.avg_impact
    ).join(
        mention_stats, Entity.entity_id == mention_stats.c.entity_id,
        isouter=not (start_date or end_date)
    ).outerjoin(
        impact_stats, Entity.entity_id == impact_stats.c.entity_id
    )

    if search_term:
        stmt = stmt.where(
            or_(
                Entity.entity_name.ilike(f"%{search_term}%"),
                Entity.entity_id.ilike(f"%{search_term}%")
            )
        )

    sort_columns = {
        "entity_name": Entity.entity_name,
        "type": Entity.entity_type,
        "id": Entity.entity_id,
        "mentions": mentions,
        "impact_count": impact_count,
        "avg_impact": impact_stats.c.avg_impact,
    }
    if sort_column and sort_direction:
        sort_expr = sort_columns.get(sort_column, mentions)
        order = sort_expr.asc() if sort_direction == "asc" else sort_expr.desc().nullslast()
    else:
        # Default sorting: by mentions descending
        order = mentions.desc()

    # entity_id breaks ties, so rows do not swap places between refreshes
    return db.execute(stmt.order_by(order, Entity.entity_id).limit(50)).all()


def _entity_table_header(sort_column, sort_direction) -> list:
    """Build the entity table header with clickable, sort-aware column buttons."""
    def sort_icon(column_name: str):
        if sort_column != column_name:
            return None
        if sort_direction == "asc":
            return icon("chevron-up", "ms-1")
        if sort_direction == "desc":
            return icon("chevron-down", "ms-1")
        return None

    def sortable_header(label: str, column_name: str, width: str) -> html.Th:
        return html.Th(
            html.Button(
                [label, sort_icon(column_name)],
                id={"type": "sort-column-btn", "column": column_name},
                className="btn btn-link text-light p-0 text-decoration-none",
                style={"cursor": "pointer"}
            ),
            style={"width": width}
        )

    return [
        html.Thead(html.Tr([
            sortable_header("Entity", "entity_name", "25%"),
            sortable_header("Type", "type", "10%"),
            sortable_header("ID/Ticker", "id", "15%"),
            sortable_header("Mentions", "mentions", "10%"),
            sortable_header("Impact Scores", "impact_count", "10%"),
            sortable_header("Avg Impact", "avg_impact", "15%"),
            html.Th("Metadata", style={"width": "15%"})
        ]))
    ]


def _format_metadata_preview(metadata_json) -> str:
    """Format the first two metadata key/value pairs, or an em dash."""
    if not metadata_json:
        return "—"
    try:
        meta = metadata_json if isinstance(metadata_json, dict) else json.loads(metadata_json)
        return ", ".join(f"{k}: {v}" for k, v in list(meta.items())[:2])
    except Exception:
        return "—"


def _avg_impact_badge(avg_impact) -> dbc.Badge:
    """Badge showing the average impact, color-coded by severity."""
    if avg_impact is None:
        return dbc.Badge("—", color="secondary")
    if avg_impact >= 0.7:
        color = "danger"
    elif avg_impact >= 0.4:
        color = "warning"
    else:
        color = "info"
    return dbc.Badge(f"{avg_impact:.2f}", color=color)


def _entity_table_row(name, entity_id, entity_type, metadata_json,
                      mentions, impact_count, avg_impact) -> html.Tr:
    """Build one row of the entity details table."""
    return html.Tr([
        html.Td(html.Strong(name, className="text-light")),
        html.Td(dbc.Badge(entity_type, color="info")),
        html.Td(html.Code(entity_id, className="text-warning")),
        html.Td(dbc.Badge(str(mentions), color="primary")),
        html.Td(dbc.Badge(str(impact_count), color="success")),
        html.Td(_avg_impact_badge(avg_impact)),
        html.Td(html.Small(_format_metadata_preview(metadata_json), className="text-muted"))
    ])


def get_entity_details_table(engine, search_term="", sort_column=None, sort_direction=None, date_range=None):
    """
    Get detailed entity table with all tracked metrics and sortable columns

    Args:
        engine: Database engine
        search_term: Search filter
        sort_column: Column to sort by (entity_name, type, id, mentions, impact_count, avg_impact)
        sort_direction: 'asc' or 'desc', None for default
        date_range: Tuple of (start_date, end_date) or None for all time
    """
    try:
        start_date, end_date = _parse_date_range(date_range)
        with Session(engine) as db:
            entities = _query_entity_details(db, search_term, sort_column, sort_direction,
                                             start_date, end_date)

        if not entities:
            message = "No entities found" if search_term else "No entities tracked yet"
            return html.P(message, className="text-muted text-center")

        table_header = _entity_table_header(sort_column, sort_direction)
        table_rows = [_entity_table_row(*row) for row in entities]

        return dbc.Table(
            table_header + [html.Tbody(table_rows)],
            striped=True,
            hover=True,
            bordered=True,
            color="dark",
            responsive=True,
            size="sm",
            className="mb-0"
        )
    except Exception as e:
        logger.error(f"Error creating entity details table: {e}", exc_info=True)
        return html.P(f"Error loading table: {str(e)[:50]}", className="text-danger")


# ---------------------------------------------------------------------------
# News volume chart
# ---------------------------------------------------------------------------

def get_news_volume_chart(engine, date_range=None):
    """Get news volume over time chart"""
    try:
        start_date, end_date = _parse_date_range(date_range)
        with Session(engine) as db:
            # Query news counts by date (SQLite-compatible)
            stmt = select(
                func.date(RawNews.fetched_at).label('date'),
                func.count(RawNews.news_id).label('count')
            ).where(
                RawNews.fetched_at.isnot(None)
            )
            if start_date:
                stmt = stmt.where(RawNews.fetched_at >= start_date)
            if end_date:
                stmt = stmt.where(RawNews.fetched_at <= end_date)

            volume_data = db.execute(stmt.group_by(
                func.date(RawNews.fetched_at)
            ).order_by('date')).all()

        if not volume_data:
            return message_figure("No data available yet<br>Run the pipeline to ingest news")

        volume_df = pd.DataFrame(volume_data, columns=['date', 'count'])

        fig = px.line(
            volume_df,
            x='date',
            y='count',
            markers=True
        )
        fig.update_traces(
            line=dict(color=ACCENT, width=2),
            marker=dict(size=6)
        )
        apply_dark_theme(
            fig,
            xaxis_title="Date",
            yaxis_title="Number of Articles",
            hovermode='x unified',
            margin=dict(l=40, r=40, t=40, b=40)
        )
        return fig
    except Exception as e:
        logger.error(f"Error creating news volume chart: {e}", exc_info=True)
        return message_figure(f"Error loading chart<br>{str(e)[:50]}", color="red")


# ---------------------------------------------------------------------------
# Entity full details (modal)
# ---------------------------------------------------------------------------

def _query_entity_news(db: Session, entity: Entity):
    """Fetch the 50 most recent news rows mentioning the entity, with context."""
    return db.execute(select(
        RawNews.news_id,
        RawNews.title,
        RawNews.source,
        RawNews.url,
        RawNews.fetched_at,
        ProcessedNews.sentiment,
        ProcessedNews.event_type,
        ProcessedNews.summary_short,
        ImpactScore.impact_score,
        NewsEntityMapping.confidence,
        NewsEntityMapping.exposure_type
    ).join(
        NewsEntityMapping, RawNews.news_id == NewsEntityMapping.news_id
    ).outerjoin(
        ProcessedNews, RawNews.news_id == ProcessedNews.news_id
    ).outerjoin(
        ImpactScore, and_(
            ImpactScore.news_id == RawNews.news_id,
            ImpactScore.entity_id == entity.entity_id
        )
    ).where(
        NewsEntityMapping.entity_id == entity.entity_id
    ).order_by(desc(RawNews.fetched_at)).limit(50)).all()


def _summarize_entity_news(news_mappings) -> tuple:
    """Aggregate sentiment stats, impact scores and event type counts.

    Returns:
        Tuple of (sentiment_stats, impact_scores, event_types).
    """
    sentiment_stats = {'positive': 0, 'neutral': 0, 'negative': 0, 'avg': 0, 'total': 0}
    impact_scores = []
    event_types = {}

    for mapping in news_mappings:
        score = _parse_sentiment_overall(mapping.sentiment)
        if score is not None:
            sentiment_stats['avg'] += score
            sentiment_stats['total'] += 1
            sentiment_stats[_classify_sentiment(score)] += 1

        if mapping.impact_score is not None:
            impact_scores.append(mapping.impact_score)

        if mapping.event_type:
            event_types[mapping.event_type] = event_types.get(mapping.event_type, 0) + 1

    if sentiment_stats['total'] > 0:
        sentiment_stats['avg'] /= sentiment_stats['total']

    return sentiment_stats, impact_scores, event_types


def _metadata_list_items(metadata) -> list:
    """Parse entity metadata into a list of html.Li items (empty on failure)."""
    if not metadata:
        return []
    try:
        meta = metadata if isinstance(metadata, dict) else json.loads(metadata)
        return [html.Li(f"{k}: {v}") for k, v in meta.items()]
    except Exception:
        return []


def _entity_stat_card(value: str, label: str, value_class: str) -> dbc.Col:
    """Build one statistics card for the entity details modal."""
    return dbc.Col([
        dbc.Card([
            dbc.CardBody([
                html.H3(value, className=f"{value_class} mb-0"),
                html.Small(label, className="text-muted")
            ], className="text-center")
        ])
    ], width=3)


def _sentiment_breakdown_column(sentiment_stats: dict) -> dbc.Col:
    """Build the sentiment breakdown column (progress bar plus badges)."""
    return dbc.Col([
        html.H5(icon_text("chart-column", "Sentiment Breakdown")),
        html.Div([
            dbc.Progress([
                dbc.Progress(value=sentiment_stats['positive'], color="success", bar=True),
                dbc.Progress(value=sentiment_stats['neutral'], color="secondary", bar=True),
                dbc.Progress(value=sentiment_stats['negative'], color="danger", bar=True)
            ], className="mb-2", style={"height": "30px"}),
            html.Div([
                dbc.Badge(f"{sentiment_stats['positive']} Positive", color="success", className="me-2"),
                dbc.Badge(f"{sentiment_stats['neutral']} Neutral", color="secondary", className="me-2"),
                dbc.Badge(f"{sentiment_stats['negative']} Negative", color="danger")
            ])
        ])
    ], width=6)


def _event_types_column(event_types: dict) -> dbc.Col:
    """Build the event types column with the ten most frequent types."""
    if event_types:
        content = html.Div([
            dbc.Badge(f"{event_type}: {count}", color="info", className="me-1 mb-1")
            for event_type, count in sorted(event_types.items(), key=lambda x: x[1], reverse=True)[:10]
        ])
    else:
        content = html.P("No event types classified", className="text-muted")
    return dbc.Col([html.H5(icon_text("trending-up", "Event Types")), content], width=6)


def _metadata_section(metadata_items: list, raw_metadata):
    """Build the metadata section, or None when the entity has no metadata."""
    if not (metadata_items or raw_metadata):
        return None
    if metadata_items:
        content = html.Ul(metadata_items, className="text-muted")
    else:
        content = html.P("No metadata available", className="text-muted")
    return html.Div([html.H5(icon_text("info", "Metadata")), content], className="mb-4")


def _news_sentiment_badge(sentiment_value):
    """Badge with the article's overall sentiment score (None when absent)."""
    if not sentiment_value:
        return None
    parsed = sentiment_value if isinstance(sentiment_value, dict) else json.loads(sentiment_value)
    overall = parsed['overall']
    if overall > SENTIMENT_THRESHOLD:
        color = "success"
    elif overall < -SENTIMENT_THRESHOLD:
        color = "danger"
    else:
        color = "secondary"
    return dbc.Badge(f"Sent: {overall:.2f}", color=color, className="me-2")


def _news_impact_badge(impact_score):
    """Badge with the article's impact score (None when absent)."""
    if impact_score is None:
        return None
    if impact_score >= 0.7:
        color = "danger"
    elif impact_score >= 0.4:
        color = "warning"
    else:
        color = "info"
    return dbc.Badge(f"Impact: {impact_score:.2f}", color=color, className="me-2")


def _entity_news_card(mapping) -> dbc.Card:
    """Build the card for one news article in the entity details modal."""
    return dbc.Card([
        dbc.CardBody([
            html.Div([
                html.Div([
                    html.A(
                        html.Strong(mapping.title or "No title", className="text-light"),
                        href=public_web_link(mapping.url),
                        target="_blank",
                        rel="noopener noreferrer",
                        className="text-decoration-none"
                    ),
                    dbc.Button(
                        icon_text("target", "Prediction"),
                        id={"type": "news-pred-detail-btn", "index": str(mapping.news_id)},
                        size="sm",
                        color="primary",
                        outline=True,
                        className="ms-2",
                        title="View prediction details for this news"
                    )
                ], className="d-flex justify-content-between align-items-start mb-2"),
                html.Div([
                    dbc.Badge(mapping.source or "Unknown", color="info", className="me-2"),
                    dbc.Badge(mapping.event_type or "No type", color="secondary", className="me-2") if mapping.event_type else None,
                    _news_sentiment_badge(mapping.sentiment),
                    _news_impact_badge(mapping.impact_score),
                    dbc.Badge(f"{mapping.exposure_type}", color="warning", className="me-2") if mapping.exposure_type else None,
                    html.Small(
                        mapping.fetched_at.strftime("%Y-%m-%d %H:%M") if mapping.fetched_at else "Unknown date",
                        className="text-muted"
                    )
                ], className="mt-2"),
                html.P(
                    mapping.summary_short or "No summary available",
                    className="text-muted mt-2 mb-0 small"
                ) if mapping.summary_short else None
            ])
        ])
    ], className="mb-2")


def get_entity_full_details(engine, entity_name):
    """Get comprehensive entity details for modal display"""
    try:
        with Session(engine) as db:
            entity = db.scalar(select(Entity).where(Entity.entity_name == entity_name).limit(1))
            if not entity:
                return "Entity not found", html.P("No data available", className="text-muted")

            news_mappings = _query_entity_news(db, entity)

        total_mentions = len(news_mappings)
        sentiment_stats, impact_scores, event_types = _summarize_entity_news(news_mappings)
        avg_impact = sum(impact_scores) / len(impact_scores) if impact_scores else 0
        metadata_items = _metadata_list_items(entity.metadata_)

        title = html.Div([
            html.H4(entity_name, className="mb-0"),
            html.Small(f"{entity.entity_type.upper()} | {entity.entity_id}", className="text-muted")
        ])

        if news_mappings:
            news_list = html.Div(
                [_entity_news_card(mapping) for mapping in news_mappings],
                style={"maxHeight": "400px", "overflowY": "auto"}
            )
        else:
            news_list = html.P("No news articles found", className="text-muted text-center")

        body = html.Div([
            dbc.Row([
                _entity_stat_card(f"{total_mentions}", "Total Mentions", "text-primary"),
                _entity_stat_card(f"{sentiment_stats['avg']:.2f}", "Avg Sentiment", "text-info"),
                _entity_stat_card(f"{avg_impact:.2f}", "Avg Impact", "text-warning"),
                _entity_stat_card(f"{len(impact_scores)}", "Impact Scores", "text-success")
            ], className="mb-4"),
            dbc.Row([
                _sentiment_breakdown_column(sentiment_stats),
                _event_types_column(event_types)
            ], className="mb-4"),
            _metadata_section(metadata_items, entity.metadata_),
            html.H5(icon_text("newspaper", f"Recent News Articles (Last {len(news_mappings)})")),
            news_list
        ])

        return title, body
    except Exception as e:
        logger.error(f"Error loading entity details for {entity_name}: {e}", exc_info=True)
        return "Error", html.P(f"Error loading details: {str(e)[:100]}", className="text-danger")


# ---------------------------------------------------------------------------
# Index trends
# ---------------------------------------------------------------------------

def _load_index_constituents() -> dict:
    """Load config/index_constituents.json from the project root."""
    # Go up 4 levels: statistics -> tabs -> gui -> src -> project root
    project_root = Path(__file__).resolve().parents[4]
    config_path = project_root / "config" / "index_constituents.json"
    with open(config_path) as f:
        return json.load(f)


def _index_monthly_trend(market_provider, index_symbol: str) -> tuple:
    """Get the index performance over the last month.

    Returns:
        Tuple of (change_pct, badge_color, trend_icon name).
    """
    try:
        index_df = market_provider.get_historical_data(index_symbol, period="1mo")
        if index_df is not None and not index_df.empty:
            current_price = index_df['Close'].iloc[-1]
            start_price = index_df['Close'].iloc[0]
            change_pct = ((current_price - start_price) / start_price) * 100
            if change_pct > 0:
                return change_pct, "success", "trending-up"
            return change_pct, "danger", "trending-down"
    except Exception:
        pass
    return 0, "secondary", "arrow-right"


def _tracked_stocks_for_index(index_data: dict, pred_counts: dict) -> list:
    """Find stocks from an index that have predictions; entity ids are tickers."""
    return [
        {"symbol": symbol, "entity_id": symbol, "pred_count": pred_counts[symbol]}
        for symbol in index_data["top_stocks"]
        if symbol in pred_counts
    ]


def _index_card(index_name: str, change_pct: float, trend_color: str,
                trend_icon: str, tracked_stocks: list) -> dbc.Card:
    """Build the card for one index with its tracked stock buttons."""
    stock_buttons = [
        dbc.Button(
            f"{stock['symbol']} ({stock['pred_count']})",
            id={"type": "stock-pred-btn", "index": stock["symbol"]},
            size="sm",
            color="primary",
            outline=True,
            className="me-2 mb-2"
        )
        for stock in tracked_stocks[:20]  # Limit to 20 stocks
    ]
    return dbc.Card([
        dbc.CardHeader([
            html.Div([
                html.H6(icon_text(trend_icon, index_name), className="mb-0"),
                dbc.Badge(
                    f"{change_pct:+.2f}% (30d)",
                    color=trend_color,
                    className="ms-2"
                )
            ], className="d-flex align-items-center justify-content-between")
        ]),
        dbc.CardBody([
            html.P(f"{len(tracked_stocks)} tracked stocks with predictions", className="text-muted small mb-2"),
            html.Div(stock_buttons)
        ])
    ], className="mb-3")


def get_index_trends(engine):
    """Get index trends and related stock predictions"""
    # The shared instance: a fresh provider per refresh had an empty cache and
    # re-downloaded every index from the network on each tick.
    from src.services.market_data import market_data

    try:
        indices = _load_index_constituents()

        with Session(engine) as db:
            pred_counts = {
                entity_id: count
                for entity_id, count in db.execute(select(
                    Prediction.entity_id, func.count()
                ).group_by(Prediction.entity_id))
            }

        index_displays = []
        for index_name, index_data in indices.items():
            tracked_stocks = _tracked_stocks_for_index(index_data, pred_counts)
            if tracked_stocks:
                # Only indices that are actually shown cost a price lookup
                change_pct, trend_color, trend_icon = _index_monthly_trend(
                    market_data, index_data["index_symbol"]
                )
                index_displays.append(
                    _index_card(index_name, change_pct, trend_color, trend_icon, tracked_stocks)
                )

        if not index_displays:
            return html.P("No tracked stocks found in major indices", className="text-muted text-center")

        return html.Div(index_displays)
    except Exception as e:
        logger.error(f"Error loading index trends: {e}", exc_info=True)
        return html.P(f"Error loading index trends: {str(e)[:100]}", className="text-danger")


# ---------------------------------------------------------------------------
# Stock predictions detail (modal)
# ---------------------------------------------------------------------------

def _prediction_status_badge(status) -> dbc.Badge:
    """Badge for the prediction status ('active'/'expired'/anything else)."""
    if status == 'active':
        return dbc.Badge("Active", color="success")
    if status == 'expired':
        return dbc.Badge("Expired", color="secondary")
    return dbc.Badge("Unknown", color="warning")


def _prediction_reasoning_text(pred) -> str:
    """Prediction reasoning, truncated to 200 characters."""
    if hasattr(pred, 'reasoning') and len(pred.reasoning) > 200:
        return pred.reasoning[:200] + "..."
    return getattr(pred, 'reasoning', 'No reasoning available')


def _prediction_card(pred, perf_data: dict) -> dbc.Card:
    """Build the card for one prediction in the stock predictions modal."""
    status_badge = _prediction_status_badge(perf_data.get('status'))
    total_return = perf_data.get('total_return_pct', 0)
    return_color = "success" if total_return > 0 else "danger" if total_return < 0 else "secondary"

    return dbc.Card([
        dbc.CardHeader([
            html.Div([
                html.Span([
                    status_badge,
                    dbc.Badge(
                        pred.horizon,
                        color="info",
                        className="ms-2"
                    ),
                    dbc.Badge(
                        f"{pred.confidence:.1%}",
                        color="primary",
                        className="ms-2"
                    )
                ]),
                html.Span([
                    dbc.Badge(
                        f"{total_return:+.2f}%",
                        color=return_color,
                        className="me-2",
                        style={"fontSize": "1rem"}
                    ),
                    dbc.Button(
                        "Details",
                        id={"type": "pred-detail-btn", "index": str(pred.prediction_id)},
                        size="sm",
                        color="primary",
                        outline=True,
                        title="View full prediction details"
                    )
                ])
            ], className="d-flex justify-content-between align-items-center")
        ]),
        dbc.CardBody([
            dbc.Row([
                dbc.Col([
                    html.Small("Entry Price", className="text-muted"),
                    html.H6(f"${perf_data.get('prediction_price', 0):.2f}")
                ], width=3),
                dbc.Col([
                    html.Small("Current Price", className="text-muted"),
                    html.H6(f"${perf_data.get('current_price', 0):.2f}")
                ], width=3),
                dbc.Col([
                    html.Small("Target", className="text-muted"),
                    html.H6(f"{pred.predicted_direction.upper()}" if hasattr(pred, 'predicted_direction') else "N/A")
                ], width=3),
                dbc.Col([
                    html.Small("Created", className="text-muted"),
                    html.H6(pred.created_at.strftime("%Y-%m-%d %H:%M"))
                ], width=3)
            ]),
            html.Hr(),
            html.P(_prediction_reasoning_text(pred), className="small text-muted mb-0")
        ])
    ], className="mb-3")


def _stock_summary_card(predictions: list, entity: Entity) -> dbc.Card:
    """Build the summary card shown above the prediction list."""
    avg_confidence = sum(p.confidence for p in predictions) / len(predictions) if predictions else 0
    return dbc.Card([
        dbc.CardBody([
            dbc.Row([
                dbc.Col([
                    html.H4(len(predictions), className="mb-0"),
                    html.Small("Total Predictions", className="text-muted")
                ], width=4),
                dbc.Col([
                    html.H4(f"{avg_confidence:.1%}", className="mb-0"),
                    html.Small("Avg Confidence", className="text-muted")
                ], width=4),
                dbc.Col([
                    html.H4(entity.entity_name, className="mb-0"),
                    html.Small("Symbol", className="text-muted")
                ], width=4)
            ])
        ])
    ], className="mb-3", color="dark", outline=True)


def get_stock_predictions_detail(engine, stock_symbol):
    """Get all predictions for a specific stock with performance data"""
    from src.gui.helpers.prediction_details_popup import _format_saved_performance

    try:
        with Session(engine) as db:
            entity = db.scalar(select(Entity).where(Entity.entity_id == stock_symbol).limit(1))
            if not entity:
                return f"{stock_symbol} - Not Found", html.P("Stock not found in database", className="text-muted")

            # Limit to the 5 most recent predictions for performance
            predictions = db.scalars(select(Prediction).where(
                Prediction.entity_id == entity.entity_id
            ).order_by(desc(Prediction.created_at)).limit(5)).all()

            if not predictions:
                return f"{stock_symbol} - No Predictions", html.P("No predictions found for this stock", className="text-muted")

            pred_cards = []
            for pred in predictions:
                try:
                    outcome = db.scalar(select(PredictionOutcome).where(
                        PredictionOutcome.prediction_id == pred.prediction_id
                    ).limit(1))
                    # Same rule as the prediction modal: performance is only
                    # formatted from a saved outcome
                    if outcome is None or outcome.actual_return is None:
                        continue

                    # Always load live prices for this modal (limited to 5 predictions)
                    perf_data = _format_saved_performance(pred, entity, outcome, load_live_prices=True)
                    if not perf_data:
                        continue

                    pred_cards.append(_prediction_card(pred, perf_data))
                except Exception as e:
                    # Skip predictions that cause errors
                    logger.error(f"Error processing prediction {pred.prediction_id}: {e}")
                    continue

            if not pred_cards:
                return f"{stock_symbol} - No Data", html.P("No performance data available", className="text-muted")

            body = html.Div([
                _stock_summary_card(predictions, entity),
                html.H5("All Predictions", className="mt-3 mb-3"),
                html.Div(pred_cards, style={"maxHeight": "600px", "overflowY": "auto"})
            ])

            return f"{stock_symbol} - {len(predictions)} Predictions", body
    except Exception as e:
        logger.error(f"Error loading stock predictions for {stock_symbol}: {e}", exc_info=True)
        return "Error", html.P(f"Error: {str(e)[:100]}", className="text-danger")
