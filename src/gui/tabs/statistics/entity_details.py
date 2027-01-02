"""Statistics tab: details of one entity."""

import json
import logging

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import and_, desc, func, select
from sqlalchemy.orm import Session

from src.gui.utils.icons import icon_text
from src.gui.utils.time_format import local_time
from src.models.analysis import ImpactScore
from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import SENTIMENT_THRESHOLD, ProcessedNews
from src.models.raw_news import RawNews
from src.utils.urls import public_web_link

from .sentiment import _classify_sentiment, _parse_sentiment_overall
from .utils import LOAD_FAILED_TEXT

logger = logging.getLogger(__name__)


# Entity full details (modal)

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
        return [html.Li(f"{k.replace('_', ' ')}: {v}") for k, v in meta.items() if v not in (None, "")]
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
    # Progress reads its value as a percentage, not as a count
    counted = sum(sentiment_stats[key] for key in ('positive', 'neutral', 'negative')) or 1
    share = {key: sentiment_stats[key] / counted * 100 for key in ('positive', 'neutral', 'negative')}
    return dbc.Col([
        html.H5(icon_text("chart-column", "Sentiment Breakdown")),
        html.Div([
            dbc.Progress([
                dbc.Progress(value=share['positive'], color="success", bar=True),
                dbc.Progress(value=share['neutral'], color="secondary", bar=True),
                dbc.Progress(value=share['negative'], color="danger", bar=True)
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
    overall = _parse_sentiment_overall(sentiment_value)
    if overall is None:
        return None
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
                        local_time(mapping.fetched_at).strftime("%Y-%m-%d %H:%M") if mapping.fetched_at else "Unknown date",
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
            # The list above stops at 50 rows, one per impact score
            total_mentions = db.scalar(select(func.count()).select_from(NewsEntityMapping).where(
                NewsEntityMapping.entity_id == entity.entity_id
            ))

        sentiment_stats, impact_scores, event_types = _summarize_entity_news(news_mappings)
        avg_impact = sum(impact_scores) / len(impact_scores) if impact_scores else 0
        metadata_items = _metadata_list_items(entity.metadata_)
        # Next to all mentions, averages of the newest ones need to say so
        newest = f", newest {len(news_mappings)}" if total_mentions > len(news_mappings) else ""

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
                _entity_stat_card(f"{sentiment_stats['avg']:.2f}" if sentiment_stats['total'] else "—", f"Avg Sentiment{newest}", "text-info"),
                _entity_stat_card(f"{avg_impact:.2f}" if impact_scores else "—", f"Avg Impact{newest}", "text-warning"),
                _entity_stat_card(f"{len(impact_scores)}", f"Impact Scores{newest}", "text-success")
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
        return "Error", html.P(LOAD_FAILED_TEXT, className="text-danger")
