"""Statistics tab: rankings and table of the entities."""

import json
import logging
from datetime import UTC, datetime, timedelta

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import icon
from src.gui.utils.tables import hide_on_phones, stack_on_phones
from src.models.analysis import ImpactScore
from src.models.entities import Entity, NewsEntityMapping
from src.models.raw_news import RawNews
from src.services.entity_queries import UNSORTED_ENTITY_ID, stands_for_something

from .sentiment import _entity_sentiment_stats
from .utils import LOAD_FAILED_TEXT, _parse_date_range

logger = logging.getLogger(__name__)


# With this many articles an average has half its weight in the entity ranking
FEW_ARTICLES = 5


# Entity lists and charts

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
            ).where(stands_for_something())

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
                        company_label(entity_id, name),
                        id={"type": "entity-detail-btn", "list": "details", "index": entity_id},
                        color="link",
                        className="text-light p-0 text-start",
                        style={"textDecoration": "none", "flex": "1", "justifyContent": "flex-start"}
                    ),
                    html.Small(entity_id or "", className="text-muted ms-1"),
                    dbc.Badge(f"{mentions}", color="info", className="ms-2")
                ], className="d-flex align-items-center py-1 border-bottom")
            )

        return html.Div(rows)
    except Exception as e:
        logger.error("Error loading top entities: %s", e, exc_info=True)
        return html.P(LOAD_FAILED_TEXT, className="text-danger")


# Top positive/negative entities

def _rank_entity_row(rank: int, entity_id: str, stats: dict, direction: str) -> html.Div:
    """Build one ranked entity row for the top positive/negative lists."""
    if direction == "positive":
        badge_order = ["positive", "neutral", "negative"]
    else:
        badge_order = ["negative", "neutral", "positive"]
    badge_colors = {"positive": "success", "neutral": "secondary", "negative": "danger"}

    icons = {"positive": "smile", "neutral": "meh", "negative": "frown"}

    return html.Div([
        html.Span(rank, className="text-muted"),
        dbc.Button(company_label(entity_id, stats["name"]), id={"type": "entity-detail-btn", "list": direction, "index": entity_id},
                   title=entity_id, color="link",
                   className="text-light justify-content-start"),
        html.Div([
            *[
                dbc.Badge([icon(icons[kind]), str(stats[kind])], color=badge_colors[kind], className="icon-text",
                          title=f"{stats[kind]} {kind} articles")
                for kind in badge_order
            ],
            html.Strong(f"{stats['avg']:+.2f}", className="rank-score", title="Average sentiment"),
        ], className="rank-badges"),
    ], className="rank-item")


def _rank_by_sentiment(entity_stats: dict, direction: str) -> list[tuple[str, dict]]:
    """Entities whose average points in one direction, the clearest first.

    The average counts less the fewer articles it rests on. Otherwise names with a
    single strong article fill the top of both lists.
    """
    sign = 1 if direction == "positive" else -1

    def strength(stats):
        return sign * stats['avg'] * stats['total'] / (stats['total'] + FEW_ARTICLES)

    matching = [(entity_id, stats) for entity_id, stats in entity_stats.items()
                if stats[direction] > 0 and sign * round(stats['avg'], 2) > 0]
    return sorted(matching, key=lambda item: (-round(strength(item[1]), 6), item[1]["name"], item[0]))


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

        entity_stats = _entity_sentiment_stats(engine, start_date, end_date)

        if not entity_stats:
            return html.P(f"No sentiment data in {range_label}", className="text-muted")

        ranked = _rank_by_sentiment(entity_stats, direction)

        if search_term:
            search_lower = search_term.lower()
            ranked = [(entity_id, stats) for entity_id, stats in ranked if search_lower in stats["name"].lower()]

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

        for rank, (entity_id, stats) in enumerate(ranked, 1):
            rows.append(_rank_entity_row(rank, entity_id, stats, direction))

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
        return html.P(LOAD_FAILED_TEXT, className="text-danger")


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


# Entity details table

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
    ).where(Entity.entity_id != UNSORTED_ENTITY_ID)

    if search_term:
        stmt = stmt.where(
            or_(
                Entity.entity_name.icontains(search_term, autoescape=True),
                Entity.entity_id.icontains(search_term, autoescape=True)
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
        known = [f"{key.replace('_', ' ')}: {value}" for key, value in meta.items() if value not in (None, "")]
        return ", ".join(known[:2]) or "—"
    except Exception:
        return "—"


def _avg_impact(avg_impact) -> html.Span:
    """Average impact; only a strong one is colored, as in the News Feed."""
    if avg_impact is None:
        return html.Span("—", className="text-muted")
    return html.Span(f"{avg_impact:.2f}", className="text-warning fw-bold" if avg_impact >= 0.4 else "")


def _entity_table_row(name, entity_id, entity_type, metadata_json,
                      mentions, impact_count, avg_impact) -> html.Tr:
    """Build one row of the entity details table."""
    return html.Tr([
        html.Td(company_label(entity_id, name) if entity_type == "company" else name, className="cell-name"),
        html.Td(entity_type, className="text-muted"),
        html.Td(entity_id),
        html.Td(f"{mentions:,}"),
        html.Td(f"{impact_count:,}"),
        html.Td(_avg_impact(avg_impact)),
        html.Td(_format_metadata_preview(metadata_json), className="text-muted small")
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

        return stack_on_phones(hide_on_phones(dbc.Table(
            table_header + [html.Tbody(table_rows)],
            striped=True,
            hover=True,
            bordered=True,
            color="dark",
            responsive=True,
            size="sm",
            className="mb-0"
        ), "Type", "Metadata"), "Entity")
    except Exception as e:
        logger.error(f"Error creating entity details table: {e}", exc_info=True)
        return html.P(LOAD_FAILED_TEXT, className="text-danger")
