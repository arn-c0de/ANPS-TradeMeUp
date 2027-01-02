"""
News Feed Tab - Browse and Filter News Articles
"""

import logging
from itertools import groupby

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, dcc, html, no_update
from sqlalchemy import desc, distinct, func, select
from sqlalchemy.orm import Session, aliased, load_only

from src.gui.tabs.news_figures import STRONG_IMPACT, load_news_figures, news_figures
from src.gui.utils.article_companies import companies_of, company_logos
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.event_names import event_name
from src.gui.utils.icons import icon_text
from src.gui.utils.key_figures import NO_FIGURES, clicked_filter, key_figure_row
from src.gui.utils.ticks import active_tab_state, live_callback, require_active_tab, tab_tick
from src.gui.utils.time_format import local_time
from src.models.analysis import ImpactScore
from src.models.data_quality import DataQualityScore
from src.models.database import SessionLocal, engine
from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import (
    SENTIMENT_THRESHOLD,
    ProcessedNews,
    analysis_failed_sql,
    sentiment_overall_sql,
)
from src.models.raw_news import RawNews
from src.services.news_records import PROCESSING_STATES, processing_state
from src.utils.cache import cached_query
from src.utils.urls import public_web_link

logger = logging.getLogger(__name__)

# Seconds the list of sources is reused; a new feed shows up that much later
_SOURCES_TTL = 300

# Articles the list shows
MAX_ROWS = 100
HIGH_IMPACT = 0.7  # as in the Statistics tab

# The types the analysis prompt allows
EVENT_TYPES = {
    "earnings": "Earnings", "guidance": "Guidance", "m_and_a": "M&A", "product": "Product",
    "regulation": "Regulation", "legal": "Legal", "personnel": "Personnel", "macro": "Macro",
    "crisis": "Crisis", "other": "Other",
}

# Icon, label, color and explanation of an article without a usable analysis
STATE_BADGES = {
    "failed": ("triangle-alert", "Failed", "warning", "The language model gave no usable answer"),
    "duplicate": ("layers", "Duplicate", "secondary", "Not analyzed. First reported as:"),
    "skipped": ("x", "Skipped", "secondary", "Not analyzed because of its low quality score"),
    "outdated": ("history", "Outdated", "secondary", "Not analyzed because it is too old"),
    "waiting": ("clock", "Waiting", "info", "Not analyzed yet"),
}


def create_layout():
    """Create news feed tab layout"""
    return dbc.Container([
        key_figure_row("news-figures"),
        dbc.Row([
            dbc.Col([
                dbc.Card([
                    dbc.CardBody([
                        dbc.Row([
                            dbc.Col([
                                dbc.Label("Company", html_for="news-entity-filter"),
                                dcc.Dropdown(
                                    id="news-entity-filter",
                                    multi=True,
                                    placeholder="All companies..."
                                )
                            ], md=True),
                            dbc.Col([
                                dbc.Label("Source", html_for="news-source-filter"),
                                dcc.Dropdown(
                                    id="news-source-filter",
                                    multi=True,
                                    placeholder="All sources..."
                                )
                            ], md=True),
                            dbc.Col([
                                dbc.Label("Event Type", html_for="news-event-filter"),
                                dcc.Dropdown(
                                    id="news-event-filter",
                                    options=[{"label": label, "value": value}
                                             for value, label in EVENT_TYPES.items()],
                                    multi=True,
                                    placeholder="All types..."
                                )
                            ], md=True),
                            dbc.Col([
                                dbc.Label("Sentiment", html_for="news-sentiment-filter"),
                                dcc.Dropdown(
                                    id="news-sentiment-filter",
                                    options=[
                                        {"label": "Positive (>0.3)", "value": "positive"},
                                        {"label": "Neutral", "value": "neutral"},
                                        {"label": "Negative (<-0.3)", "value": "negative"}
                                    ],
                                    placeholder="All sentiment..."
                                )
                            ], md=True),
                            dbc.Col([
                                dbc.Label("Status", html_for="news-state-filter"),
                                dcc.Dropdown(
                                    id="news-state-filter",
                                    options=[{"label": state.capitalize(), "value": state}
                                             for state in PROCESSING_STATES],
                                    multi=True,
                                    placeholder="Any status..."
                                )
                            ], md=True),
                            dbc.Col([
                                dbc.Label("Search", html_for="news-search-input"),
                                dbc.Input(
                                    id="news-search-input",
                                    type="text",
                                    # Milliseconds without typing: the search reads the text of all articles
                                    debounce=500,
                                    placeholder="Search keywords..."
                                )
                            ], md=True)
                        ])
                    ], className="filter-bar")
                ])
            ], width=12)
        ], className="mb-3"),
        dbc.Row([
            dbc.Col([
                html.Div(
                    id="news-feed",
                    className="load-area",
                    style={"maxHeight": "calc(100vh - 290px)", "minHeight": "320px", "overflowY": "auto"}
                )
            ], width=12)
        ])
    ], fluid=True)


def _filtered(stmt, state, sources, events, sentiment, search, states, entities):
    """Apply the filters of the tab; ``state`` is the expression for the processing state."""
    if entities:
        stmt = stmt.where(RawNews.news_id.in_(
            select(NewsEntityMapping.news_id).where(NewsEntityMapping.entity_id.in_(entities))))

    if sources:
        stmt = stmt.where(RawNews.source.in_(sources))

    if events:
        stmt = stmt.where(ProcessedNews.event_type.in_(events))

    if states:
        stmt = stmt.where(state.in_(states))

    if sentiment:
        # An analysed article without a score counts as neutral, as on its badge
        score = func.coalesce(sentiment_overall_sql(), 0)
        stmt = stmt.where(
            func.jsonb_typeof(ProcessedNews.sentiment) != "null",
            ~analysis_failed_sql(),
            {
                "positive": score > SENTIMENT_THRESHOLD,
                "negative": score < -SENTIMENT_THRESHOLD,
                "neutral": score.between(-SENTIMENT_THRESHOLD, SENTIMENT_THRESHOLD),
            }[sentiment],
        )

    if search and len(search) > 0:
        stmt = stmt.where(
            (RawNews.title.icontains(search, autoescape=True)) |
            (RawNews.full_text.icontains(search, autoescape=True))
        )
    return stmt


def _max_impacts(db: Session, news_ids: list) -> dict[str, float]:
    """Highest impact score per article; empty if the scores cannot be read."""
    try:
        return {
            str(news_id): max_impact
            for news_id, max_impact in db.execute(select(
                ImpactScore.news_id, func.max(ImpactScore.impact_score)
            ).where(ImpactScore.news_id.in_(news_ids)).group_by(ImpactScore.news_id))
        }
    except Exception as e:
        # Log error but continue - impact scores are optional
        logger.warning(f"Error loading impact scores: {e}")
        return {}


def _sentiment_badge(processed: ProcessedNews | None) -> dbc.Badge | None:
    if not processed or not processed.sentiment or (processed.llm_metadata or {}).get("fallback"):
        return None
    score = (processed.sentiment.get('overall') or 0) if isinstance(processed.sentiment, dict) else 0
    if score > SENTIMENT_THRESHOLD:
        return dbc.Badge(icon_text("smile", "Positive"), color="success")
    if score < -SENTIMENT_THRESHOLD:
        return dbc.Badge(icon_text("frown", "Negative"), color="danger")
    return dbc.Badge(icon_text("meh", "Neutral"), color="secondary")


def _event_badge(processed: ProcessedNews | None) -> dbc.Badge | None:
    if not processed or not processed.event_type:
        return None
    return dbc.Badge(event_name(processed.event_type), color="primary")


def _state_badge(article_state: str, original_title: str | None, max_impact: float | None) -> dbc.Badge:
    """Why an article was not analyzed, otherwise its impact."""
    if article_state in STATE_BADGES:
        badge_icon, label, color, explanation = STATE_BADGES[article_state]
        return dbc.Badge(
            icon_text(badge_icon, label), color=color,
            title=f"{explanation} {original_title}" if original_title else explanation,
        )
    if max_impact is not None:
        # Strength, not direction: green would read as good news
        return dbc.Badge(
            [html.Span(className="meter", style={"--share": f"{max_impact:.0%}"}), f"{max_impact:.2f}"],
            color="warning" if max_impact >= STRONG_IMPACT else "secondary",
            title=f"Impact {max_impact:.2f}, from 0 to 1",
        )
    return dbc.Badge("No Impact", color="secondary")


def _weight(max_impact: float | None) -> str:
    """Class for the headline: the stronger the impact, the louder."""
    if max_impact is None or max_impact < STRONG_IMPACT:
        return "impact-low"
    return "impact-high" if max_impact >= HIGH_IMPACT else ""


def _news_row(raw_news: RawNews, processed: ProcessedNews | None, article_state: str,
              original_title: str | None, max_impact: float | None,
              companies: list[tuple[str, str]]) -> tuple[str, html.Div]:
    """Day and row of an article."""
    fetched = raw_news.fetched_at and local_time(raw_news.fetched_at)
    return (fetched.strftime("%A, %d %B %Y") if fetched else "No date", html.Div([
        html.Span(fetched.strftime("%H:%M") if fetched else "", className="news-time"),
        html.Div([
            html.A(raw_news.title, href=public_web_link(raw_news.url), target="_blank",
                   rel="noopener noreferrer", className="news-title"),
            html.Span(raw_news.source, className="news-source"),
        ], className="news-main"),
        company_logos(companies),
        html.Div([_event_badge(processed), _sentiment_badge(processed),
                  _state_badge(article_state, original_title, max_impact)], className="news-badges"),
    ], className=f"news-row {_weight(max_impact)}".strip()))


def _day_card(day: str, rows: list[html.Div]) -> dbc.Card:
    return dbc.Card([
        dbc.CardHeader([
            html.H6(icon_text("calendar", day)),
            html.Span(f"{len(rows)} articles", className="text-muted small"),
        ]),
        html.Div(rows),
    ], className="mb-3")


def get_news_feed(engine, sources=None, events=None, sentiment=None, search=None, states=None, entities=None):
    """Get news feed with filters"""
    with Session(engine) as db:
        original = aliased(RawNews)
        state = processing_state()
        stmt = select(RawNews, ProcessedNews, state, original.title).outerjoin(
            ProcessedNews, RawNews.news_id == ProcessedNews.news_id
        ).outerjoin(
            DataQualityScore, RawNews.news_id == DataQualityScore.news_id
        ).outerjoin(
            original, original.news_id == DataQualityScore.duplicate_of
        ).options(
            # Only what a card shows; the article text alone is most of the row
            load_only(RawNews.title, RawNews.url, RawNews.source, RawNews.fetched_at),
            load_only(ProcessedNews.sentiment, ProcessedNews.event_type, ProcessedNews.llm_metadata),
        )
        stmt = _filtered(stmt, state, sources, events, sentiment, search, states, entities)
        results = db.execute(stmt.order_by(desc(RawNews.fetched_at)).limit(MAX_ROWS + 1)).all()

        if not results:
            if db.scalar(select(RawNews.news_id).limit(1)) is None:
                return dbc.Alert("No news yet. \"Fetch RSS\" at the top right collects some.", color="info")
            return dbc.Alert("No news articles match your filters.", color="info")

        more, results = len(results) > MAX_ROWS, results[:MAX_ROWS]
        impacts = _max_impacts(db, [raw_news.news_id for raw_news, *_ in results])
        companies = companies_of(db, [raw_news.news_id for raw_news, *_ in results])
        rows = [_news_row(raw_news, *rest, impacts.get(str(raw_news.news_id)), companies.get(raw_news.news_id, []))
                for raw_news, *rest in results]

        # Newest first, so each day is one run of rows
        return html.Div([
            *(_day_card(day, [row for _, row in items]) for day, items in groupby(rows, key=lambda row: row[0])),
            html.P(f"The newest {MAX_ROWS} articles. Use the filters to find older ones.",
                   className="text-muted small text-center") if more else None,
        ])


@cached_query(key_prefix="news:entities", ttl=_SOURCES_TTL, skip_empty=True)
def get_company_options(engine) -> list[dict]:
    """Everything articles are about, for the filter, the most frequent first."""
    with Session(engine) as db:
        return [{"label": f"{name} ({entity_id})", "value": entity_id} for entity_id, name in db.execute(
            select(Entity.entity_id, Entity.entity_name)
            .join(NewsEntityMapping, NewsEntityMapping.entity_id == Entity.entity_id)
            .group_by(Entity.entity_id, Entity.entity_name).order_by(func.count().desc(), Entity.entity_name))]


@cached_query(key_prefix="news:sources", ttl=_SOURCES_TTL, skip_empty=True)
def get_source_options() -> list[dict]:
    """Every source with an article, for the filter; reads all articles."""
    try:
        with SessionLocal() as db:
            sources = db.execute(select(distinct(RawNews.source)).order_by(RawNews.source)).all()
            return [{"label": src[0], "value": src[0]} for src in sources if src[0]]
    except Exception:
        return []


def register_callbacks(app):
    """Register news tab callbacks."""

    @live_callback(
        app,
        Output("news-source-filter", "options"),
        tab_tick("news"),
        prevent_initial_call=True,
    )
    def update_news_source_options(n):
        return get_source_options()

    @live_callback(app, Output("news-entity-filter", "options"), tab_tick("news"), prevent_initial_call=True)
    @safe_callback()
    def update_news_company_options(_tick):
        return get_company_options(engine)

    @live_callback(app, Output("news-figures", "children"), tab_tick("news"), prevent_initial_call=True)
    @safe_callback(default_return=NO_FIGURES)
    def update_news_figures(_tick):
        return news_figures(load_news_figures(engine), EVENT_TYPES)

    @app.callback(
        [Output("news-state-filter", "value"), Output("news-sentiment-filter", "value"),
         Output("news-event-filter", "value")],
        Input({"type": "figure-filter", "tab": "news", "field": ALL, "value": ALL}, "n_clicks"),
        [State("news-state-filter", "value"), State("news-sentiment-filter", "value"),
         State("news-event-filter", "value")],
        prevent_initial_call=True,
    )
    def filter_by_figure(_clicks, states, sentiment, events):
        field, value = clicked_filter()
        if field == "sentiment":
            return no_update, None if sentiment == value else value, no_update
        if field == "event":
            return no_update, no_update, None if events == [value] else [value]
        return None if states == [value] else [value], no_update, no_update

    @live_callback(
        app,
        Output("news-feed", "children"),
        [
            tab_tick("news"),
            Input("news-source-filter", "value"),
            Input("news-event-filter", "value"),
            Input("news-sentiment-filter", "value"),
            Input("news-search-input", "value"),
            Input("news-state-filter", "value"),
            Input("news-entity-filter", "value"),
        ],
        [active_tab_state()],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load news feed"), className="text-warning p-3"))
    def update_news_feed(n, sources, events, sentiment, search, states, entities, active_tab):
        require_active_tab(active_tab, "news")
        return get_news_feed(engine, sources, events, sentiment, search, states, entities)
