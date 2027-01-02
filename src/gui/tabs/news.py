"""
News Feed Tab - Browse and Filter News Articles
"""

from itertools import groupby

import dash_bootstrap_components as dbc
from dash import Input, Output, dcc, html
from sqlalchemy import desc, distinct, func, select
from sqlalchemy.orm import Session, aliased, load_only

from src.gui.utils.callbacks import safe_callback
from src.gui.utils.icons import icon_text
from src.gui.utils.ticks import active_tab_state, live_callback, require_active_tab, tab_tick
from src.models.analysis import ImpactScore
from src.models.data_quality import DataQualityScore
from src.models.database import SessionLocal, engine
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.services.news_records import PROCESSING_STATES, processing_state
from src.utils.urls import public_web_link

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
        dbc.Row([
            dbc.Col([
                dbc.Card([
                    dbc.CardBody([
                        dbc.Row([
                            dbc.Col([
                                dbc.Label("Source"),
                                dcc.Dropdown(
                                    id="news-source-filter",
                                    multi=True,
                                    placeholder="All sources..."
                                )
                            ], md=True),
                            dbc.Col([
                                dbc.Label("Event Type"),
                                dcc.Dropdown(
                                    id="news-event-filter",
                                    options=[{"label": label, "value": value}
                                             for value, label in EVENT_TYPES.items()],
                                    multi=True,
                                    placeholder="All types..."
                                )
                            ], md=True),
                            dbc.Col([
                                dbc.Label("Sentiment"),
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
                                dbc.Label("Status"),
                                dcc.Dropdown(
                                    id="news-state-filter",
                                    options=[{"label": state.capitalize(), "value": state}
                                             for state in PROCESSING_STATES],
                                    multi=True,
                                    placeholder="Any status..."
                                )
                            ], md=True),
                            dbc.Col([
                                dbc.Label("Search"),
                                dbc.Input(
                                    id="news-search-input",
                                    type="text",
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
                    style={"maxHeight": "calc(100vh - 170px)", "overflowY": "auto"}
                )
            ], width=12)
        ])
    ], fluid=True)


def get_news_feed(engine, sources=None, events=None, sentiment=None, search=None, states=None):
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
            load_only(ProcessedNews.sentiment, ProcessedNews.event_type),
        )

        # Apply filters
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
                {
                    "positive": score > 0.3,
                    "negative": score < -0.3,
                    "neutral": score.between(-0.3, 0.3),
                }[sentiment],
            )

        if search and len(search) > 0:
            search_term = f"%{search.lower()}%"
            stmt = stmt.where(
                (RawNews.title.ilike(search_term)) |
                (RawNews.full_text.ilike(search_term))
            )

        results = db.execute(stmt.order_by(desc(RawNews.fetched_at)).limit(100)).all()

        if not results:
            return dbc.Alert("No news articles match your filters.", color="info")

        # Get all news IDs for batch loading impact scores
        news_ids = [raw_news.news_id for raw_news, *_ in results]

        # Load all impact scores in one query
        impact_scores_dict = {}
        if news_ids:
            try:
                impact_scores_dict = {
                    str(news_id): max_impact
                    for news_id, max_impact in db.execute(select(
                        ImpactScore.news_id, func.max(ImpactScore.impact_score)
                    ).where(
                        ImpactScore.news_id.in_(news_ids)
                    ).group_by(ImpactScore.news_id))
                }
            except Exception as e:
                # Log error but continue - impact scores are optional
                import logging
                logger = logging.getLogger(__name__)
                logger.warning(f"Error loading impact scores: {e}")

        rows = []
        for raw_news, processed, article_state, original_title in results:
            # Get max impact score for this news article
            # Convert UUID to string for lookup (handles both UUID objects and strings)
            news_id_key = str(raw_news.news_id) if raw_news.news_id else None
            max_impact = impact_scores_dict.get(news_id_key) if news_id_key else None

            # Sentiment badge
            sentiment_badge = None
            if processed and processed.sentiment:
                sent_val = processed.sentiment.get('overall', 0) if isinstance(processed.sentiment, dict) else 0
                if sent_val > 0.3:
                    sentiment_badge = dbc.Badge(icon_text("smile", "Positive"), color="success")
                elif sent_val < -0.3:
                    sentiment_badge = dbc.Badge(icon_text("frown", "Negative"), color="danger")
                else:
                    sentiment_badge = dbc.Badge(icon_text("meh", "Neutral"), color="secondary")

            # Event badge
            event_badge = None
            if processed and processed.event_type:
                event_badge = dbc.Badge(processed.event_type.replace("_", " ").upper(), color="primary")

            # Impact score badge with color coding
            impact_badge = None
            if article_state in STATE_BADGES:
                badge_icon, label, color, explanation = STATE_BADGES[article_state]
                impact_badge = dbc.Badge(
                    icon_text(badge_icon, label), color=color,
                    title=f"{explanation} {original_title}" if original_title else explanation,
                )
            elif max_impact is not None:
                # Color coding: high (>=0.4) = success, medium (0.3-0.4) = warning, low (<0.3) = secondary
                if max_impact >= 0.4:
                    impact_color = "success"
                elif max_impact >= 0.3:
                    impact_color = "warning"
                else:
                    impact_color = "secondary"

                impact_badge = dbc.Badge(
                    f"Impact {max_impact:.2f}",
                    color=impact_color
                )
            else:
                # Show "No Impact" badge if no impact score calculated yet
                impact_badge = dbc.Badge(
                    "No Impact",
                    color="secondary",
                    style={"opacity": "0.6"}
                )

            fetched = raw_news.fetched_at
            rows.append((fetched.strftime("%A, %d %B %Y") if fetched else "No date", html.Div([
                html.Span(fetched.strftime("%H:%M") if fetched else "", className="news-time"),
                html.Div([
                    html.A(raw_news.title, href=public_web_link(raw_news.url), target="_blank",
                           rel="noopener noreferrer", className="news-title"),
                    html.Span(raw_news.source, className="news-source"),
                ], className="news-main"),
                html.Div([event_badge, sentiment_badge, impact_badge], className="news-badges"),
            ], className="news-row")))

        # Newest first, so each day is one run of rows
        groups = [(day, [row for _, row in items]) for day, items in groupby(rows, key=lambda row: row[0])]
        return html.Div([
            dbc.Card([
                dbc.CardHeader([
                    html.H6(icon_text("calendar", day)),
                    html.Span(f"{len(items)} articles", className="text-muted small"),
                ]),
                html.Div(items),
            ], className="mb-3")
            for day, items in groups
        ])


def register_callbacks(app):
    """Register news tab callbacks."""

    @app.callback(
        Output("news-source-filter", "options"),
        tab_tick("news"),
        prevent_initial_call=True,
    )
    def update_news_source_options(n):
        try:
            with SessionLocal() as db:
                sources = db.execute(select(distinct(RawNews.source)).order_by(RawNews.source)).all()
                return [{"label": src[0], "value": src[0]} for src in sources if src[0]]
        except Exception:
            return []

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
        ],
        [active_tab_state()],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=html.Div(icon_text("triangle-alert", "Unable to load news feed"), className="text-warning p-3"))
    def update_news_feed(n, sources, events, sentiment, search, states, active_tab):
        require_active_tab(active_tab, "news")
        return get_news_feed(engine, sources, events, sentiment, search, states)
