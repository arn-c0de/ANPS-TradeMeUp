"""
News Feed Tab - Browse and Filter News Articles
"""

import dash_bootstrap_components as dbc
from dash import Input, Output, dcc, html
from sqlalchemy import desc, distinct, func, select
from sqlalchemy.orm import Session, load_only

from src.gui.utils.callbacks import safe_callback
from src.gui.utils.icons import icon_text
from src.gui.utils.ticks import (
    active_tab_state,
    digest_output,
    digest_state,
    require_active_tab,
    send_if_changed,
    tab_tick,
)
from src.models.analysis import ImpactScore
from src.models.database import SessionLocal, engine
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.utils.urls import public_web_link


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
                            ], width=3),
                            dbc.Col([
                                dbc.Label("Event Type"),
                                dcc.Dropdown(
                                    id="news-event-filter",
                                    options=[
                                        {"label": "Earnings", "value": "earnings"},
                                        {"label": "M&A", "value": "ma"},
                                        {"label": "Guidance", "value": "guidance"},
                                        {"label": "Product", "value": "product"},
                                        {"label": "Regulatory", "value": "regulatory"}
                                    ],
                                    multi=True,
                                    placeholder="All types..."
                                )
                            ], width=3),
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
                            ], width=3),
                            dbc.Col([
                                dbc.Label("Search"),
                                dbc.Input(
                                    id="news-search-input",
                                    type="text",
                                    placeholder="Search keywords..."
                                )
                            ], width=3)
                        ])
                    ])
                ])
            ], width=12)
        ], className="mb-3"),
        dbc.Row([
            dbc.Col([
                html.Div(
                    id="news-feed",
                    style={"maxHeight": "1200px", "overflowY": "auto"}
                )
            ], width=12)
        ])
    ], fluid=True)


def get_news_feed(engine, sources=None, events=None, sentiment=None, search=None):
    """Get news feed with filters"""
    with Session(engine) as db:
        stmt = select(RawNews, ProcessedNews).outerjoin(
            ProcessedNews, RawNews.news_id == ProcessedNews.news_id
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
        news_ids = [raw_news.news_id for raw_news, _ in results]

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

        cards = []
        for raw_news, processed in results:
            # Get max impact score for this news article
            # Convert UUID to string for lookup (handles both UUID objects and strings)
            news_id_key = str(raw_news.news_id) if raw_news.news_id else None
            max_impact = impact_scores_dict.get(news_id_key) if news_id_key else None

            # Sentiment badge
            sentiment_badge = None
            if processed and processed.sentiment:
                sent_val = processed.sentiment.get('overall', 0) if isinstance(processed.sentiment, dict) else 0
                if sent_val > 0.3:
                    sentiment_badge = dbc.Badge(icon_text("smile", "Positive"), color="success", className="ms-2")
                elif sent_val < -0.3:
                    sentiment_badge = dbc.Badge(icon_text("frown", "Negative"), color="danger", className="ms-2")
                else:
                    sentiment_badge = dbc.Badge(icon_text("meh", "Neutral"), color="secondary", className="ms-2")

            # Event badge
            event_badge = None
            if processed and processed.event_type:
                event_badge = dbc.Badge(processed.event_type.upper(), color="primary", className="ms-2")

            # Impact score badge with color coding
            impact_badge = None
            if max_impact is not None:
                # Color coding: high (>=0.4) = success, medium (0.3-0.4) = warning, low (<0.3) = secondary
                if max_impact >= 0.4:
                    impact_color = "success"
                elif max_impact >= 0.3:
                    impact_color = "warning"
                else:
                    impact_color = "secondary"

                impact_badge = dbc.Badge(
                    f"Impact: {max_impact:.2f}",
                    color=impact_color,
                    className="ms-2"
                )
            else:
                # Show "No Impact" badge if no impact score calculated yet
                impact_badge = dbc.Badge(
                    "No Impact",
                    color="secondary",
                    className="ms-2",
                    style={"opacity": "0.6"}
                )

            card = dbc.Card([
                dbc.CardBody([
                    html.Div([
                        html.Div([
                            html.A(
                                raw_news.title,
                                href=public_web_link(raw_news.url),
                                target="_blank",
                                rel="noopener noreferrer",
                                className="text-light text-decoration-none news-title"
                            ),
                            html.Span([sentiment_badge, event_badge, impact_badge], className="ms-2")
                        ], className="d-flex align-items-start mb-1"),
                        html.Div([
                            dbc.Badge(raw_news.source, color="secondary", className="me-2 badge-sm"),
                            html.Small(
                                raw_news.fetched_at.strftime("%d.%m.%Y %H:%M") if raw_news.fetched_at else "N/A",
                                className="text-muted"
                            )
                        ], className="d-flex align-items-center")
                    ])
                ], className="py-2 px-3")
            ], className="mb-2 news-card-compact")

            cards.append(card)

        return html.Div(cards)


def register_callbacks(app):
    """Register news tab callbacks."""

    @app.callback(
        Output("news-source-filter", "options"),
        tab_tick("news"),
    )
    def update_news_source_options(n):
        try:
            with SessionLocal() as db:
                sources = db.execute(select(distinct(RawNews.source)).order_by(RawNews.source)).all()
                return [{"label": src[0], "value": src[0]} for src in sources if src[0]]
        except Exception:
            return []

    @app.callback(
        [Output("news-feed", "children"), digest_output("news-feed")],
        [
            tab_tick("news"),
            Input("news-source-filter", "value"),
            Input("news-event-filter", "value"),
            Input("news-sentiment-filter", "value"),
            Input("news-search-input", "value"),
        ],
        [active_tab_state(), digest_state("news-feed")],
    )
    @safe_callback(default_return=(html.Div(icon_text("triangle-alert", "Unable to load news feed"), className="text-warning p-3"), None))
    def update_news_feed(n, sources, events, sentiment, search, active_tab, shown_digest):
        require_active_tab(active_tab, "news")
        return send_if_changed(get_news_feed(engine, sources, events, sentiment, search), shown_digest)
