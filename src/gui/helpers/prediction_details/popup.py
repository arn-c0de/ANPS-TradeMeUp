"""Prediction dialog: the modal and its contents, used by several tabs."""

import logging

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import and_, select
from sqlalchemy.orm import Session, defer, joinedload

from src.gui.utils.company_logos import company_logo
from src.gui.utils.icons import direction_icon, icon, icon_text
from src.gui.utils.time_format import local_time
from src.models.analysis import ImpactScore
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.processed_news import SENTIMENT_THRESHOLD, ProcessedNews
from src.models.raw_news import RawNews
from src.services.horizon_outcomes import HORIZON_SESSIONS
from src.utils.json_helpers import bounded_number
from src.utils.json_helpers import ensure_dict as _ensure_dict
from src.utils.json_helpers import ensure_list as _ensure_list
from src.utils.prediction_math import (
    direction_from_probabilities,
    get_daily_volatility,
    get_expected_return_pct,
)
from src.utils.urls import public_web_link

from .performance import _build_performance_section, _resolve_performance
from .simulation import (
    _build_exit_strategy_section,
    _build_simulation_section,
    _load_latest_simulation,
)

logger = logging.getLogger(__name__)


def _sentiment_scores(sentiment: dict) -> list:
    """Overall score and its confidence; gray between the limits of the News Feed, or if unknown."""
    overall, confidence = (bounded_number(sentiment.get(key), low, 1.0, None)
                           for key, low in (("overall", -1.0), ("confidence", 0.0)))
    tone = ("text-muted" if overall is None or abs(overall) <= SENTIMENT_THRESHOLD
            else "text-success" if overall > 0 else "text-danger")
    return [
        html.Strong("Sentiment: "),
        html.Span(f"Overall {overall:.2f}" if overall is not None else "unknown", className=tone),
        " | ",
        html.Strong("Confidence: "),
        html.Span(f"{confidence:.2f}" if confidence is not None else "\u2014", className="text-info"),
    ]


def _build_modal_title(pred: Prediction, entity: Entity | None, entity_name: str,
                       direction: str) -> html.Div:
    """Build the modal title with a clickable chart button for the entity."""
    # Use entity_id (ticker) in button index, show entity_name as text
    ticker_symbol = entity.entity_id if entity else pred.entity_id
    return html.Div([
        html.Span(company_logo(ticker_symbol, entity_name), className="me-2 d-inline-flex"),
        dbc.Button(
            icon_text("chart-candlestick", entity_name),
            id={"type": "open-chart-btn", "index": ticker_symbol},
            color="link",
            className="p-0 text-decoration-none text-primary",
            style={"fontSize": "inherit", "fontWeight": "600"},
            title=f"Open {entity_name} chart",
            n_clicks=0
        ),
        html.Span(f"{direction.upper()} prediction", className="text-muted ms-2 me-3 small d-none d-md-inline"),
        dbc.Button(icon("waypoints"), id={"type": "graph-open", "symbol": ticker_symbol, "where": "prediction"}, color="secondary",
                   outline=True, size="sm", title="Show its connections in the graph", n_clicks=0),
    ], className="d-flex align-items-center")


def _build_news_section(db: Session, pred: Prediction):
    """Build the related news card (or a note if no news is linked)."""
    news_ids = _ensure_list(pred.related_news_ids, [])
    if not news_ids:
        return dbc.Card([
            dbc.CardHeader(html.Div(icon_text("newspaper", "News"), style={"fontWeight": "bold"}), className="py-1"),
            dbc.CardBody(html.Small("No related news found", className="text-muted"), className="py-2"),
        ], className="mb-2")

    # Extract first news ID from the array
    if isinstance(news_ids, list) and len(news_ids) > 0:
        news_id = news_ids[0]
    else:
        news_id = news_ids

    # OPTIMIZED: Combine 3 separate queries into single JOIN query
    # This reduces 3 database roundtrips to just 1
    news_data = db.execute(select(
        RawNews, ProcessedNews, ImpactScore
    ).outerjoin(
        ProcessedNews,
        RawNews.news_id == ProcessedNews.news_id
    ).outerjoin(
        ImpactScore,
        and_(
            ImpactScore.news_id == RawNews.news_id,
            ImpactScore.entity_id == pred.entity_id
        )
    ).options(defer(ProcessedNews.embedding)).where(
        RawNews.news_id == news_id
    ).limit(1)).first()

    # Unpack results
    raw_news, processed, impact = news_data if news_data else (None, None, None)
    article_url = public_web_link(raw_news.url) if raw_news else None

    return dbc.Card([
        dbc.CardHeader(html.Div(icon_text("newspaper", "News"), style={"fontWeight": "bold"}), className="py-1"),
        dbc.CardBody([
            html.A(
                raw_news.title if raw_news else "Unknown",
                href=article_url,
                target="_blank",
                rel="noopener noreferrer",
                className="text-primary mb-1",
                style={"fontWeight": "500", "textDecoration": "none", "display": "block", "cursor": "pointer"}
            ) if article_url else html.Div(
                raw_news.title if raw_news else "Unknown",
                className="text-primary mb-1",
                style={"fontWeight": "500"}
            ),
            html.Small([
                html.Strong("Source: "),
                html.Span(raw_news.source if raw_news else "Unknown"),
                " | ",
                html.Strong("Published: "),
                html.Span(local_time(raw_news.published_at).strftime("%Y-%m-%d %H:%M") if raw_news and raw_news.published_at else "Unknown")
            ], className="d-block mb-2"),
            html.Small(raw_news.full_text[:300] + "..." if raw_news and raw_news.full_text and len(raw_news.full_text) > 300
                   else raw_news.full_text if raw_news and raw_news.full_text else "No content available",
                   className="text-muted d-block", style={"maxHeight": "120px", "overflowY": "auto"}),
            html.Hr(className="my-2") if processed else None,
            html.Small([
                # A failed analysis only holds placeholders
                *_sentiment_scores({} if _ensure_dict(processed.llm_metadata, {}).get("fallback")
                                   else _ensure_dict(processed.sentiment, {})),
                " | ",
                html.Strong("Event: "),
                dbc.Badge(processed.event_type, color="primary", className="py-0 px-1") if processed.event_type else ""
            ], className="d-block") if processed and processed.sentiment else None,
            html.Hr(className="my-2") if impact else None,
            html.Small([
                html.Strong("Impact: "),
                html.Span(f"{impact.impact_score:.3f}", className="text-warning")
            ], className="d-block") if impact else None
        ], className="py-2")
    ], className="mb-2")


def _build_drivers_section(pred: Prediction) -> dbc.Card:
    """Build the key drivers card (top 5 drivers with importance bars)."""
    drivers = _ensure_list(pred.key_drivers, [])
    return dbc.Card([
        dbc.CardHeader(html.Div(icon_text("target", "Key Drivers"), style={"fontWeight": "bold"}), className="py-1"),
        dbc.CardBody([
            dbc.Table([
                html.Thead(html.Tr([
                    html.Th("Feature"),
                    html.Th("Importance"),
                    html.Th("Weight")
                ])),
                html.Tbody([
                    html.Tr([
                        html.Td(str(d.get('driver') or 'Unknown').replace('_', ' ').capitalize()),
                        html.Td(
                            dbc.Progress(value=d.get('importance', 0) * 100,
                                       className="mb-0", style={"height": "14px"})
                        ),
                        html.Td(f"{d.get('importance', 0):.1%}")
                    ]) for d in drivers[:5]  # Top 5
                ])
            ], bordered=True, striped=True, size="sm") if drivers else html.Small("No driver data available", className="text-muted")
        ], className="py-2")
    ], className="mb-2")


def _build_overview_row(pred: Prediction, direction: str) -> dbc.Row:
    """Build the overview row: direction, confidence, expected return, horizon."""
    figures = (
        ("Direction", [direction_icon(direction), f" {direction.upper()}"]),
        ("Confidence", f"{pred.confidence:.1%}"),
        ("Expected Return", f"{get_expected_return_pct(pred):.2f}%"),
        ("Horizon", pred.horizon),
    )
    return dbc.Row([
        dbc.Col(dbc.Card(dbc.CardBody([
            html.H5(value, className="text-center mb-0"),
            html.Small(label, className="text-center text-muted d-block"),
        ], className="py-1 px-2")), width=3)
        for label, value in figures
    ], className="prediction-overview mb-2")


def _build_direction_probabilities_section(probs: dict) -> dbc.Row:
    """Build the direction probabilities section: one bar, as the three parts add up to 100%."""
    parts = [(name, probs.get(name) or 0, color)
             for name, color in (("up", "success"), ("flat", "secondary"), ("down", "danger"))]
    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader(html.Div(icon_text("chart-column", "Direction Probabilities"), style={"fontWeight": "bold"}), className="py-1"),
                dbc.CardBody([
                    dbc.Progress([
                        dbc.Progress(value=value * 100, color=color, bar=True) for _, value, color in parts if value
                    ], className="mb-2", style={"height": "12px"}),
                    html.Div([
                        html.Span([direction_icon(name), f" {name.capitalize()} ", html.Strong(f"{value:.1%}")])
                        for name, value, _ in parts
                    ], className="probability-legend"),
                ], className="py-2")
            ])
        ], width=12)
    ], className="mb-2")


def _build_model_info_section(pred: Prediction) -> dbc.Row:
    """Build the model info section (version, creation time, volatility, prediction ID)."""
    volatility = get_daily_volatility(pred, HORIZON_SESSIONS.get(pred.horizon, 0))
    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader(html.Div(icon_text("bot", "Model Info"), style={"fontWeight": "bold"}), className="py-1"),
                dbc.CardBody([
                    html.Small([
                        html.Strong("Version: "),
                        html.Span(pred.model_version or "Unknown"),
                        " | ",
                        html.Strong("Created: "),
                        html.Span(local_time(pred.created_at).strftime("%Y-%m-%d %H:%M") if pred.created_at else "Unknown"),
                        *([" | ", html.Strong("Volatility: "), f"{volatility[0]:.2f}% a day",
                           html.Span(", assumed as the price history was missing", className="text-warning")
                           if volatility[1] else None] if volatility else []),
                        html.Br(),
                        html.Strong("ID: "),
                        html.Code(str(pred.prediction_id))
                    ], className="d-block")
                ], className="py-2")
            ])
        ], width=12)
    ], className="mt-2")


def get_prediction_details(engine, prediction_id, load_performance=False, portfolio_capital=100000, currency="USD",
                           risk_adjustment=0.3, live_pending=False):
    """Get detailed information about a prediction

    Args:
        engine: Database engine
        prediction_id: UUID of prediction to show details for
        load_performance: Whether to load live performance data (slow)
        portfolio_capital: Total portfolio capital for position sizing
        currency: Currency symbol (USD/EUR/GBP)
        risk_adjustment: Risk adjustment factor (0-1)
        live_pending: Saved figures are shown until the live ones arrive

    Returns:
        Tuple of (title, body_content, sync_trigger) where sync_trigger is a dict to notify UI refresh or None
    """
    try:
        with Session(engine) as db:
            # OPTIMIZED: Get prediction with eager loading for entity in single query
            # This eliminates N+1 query problem by using JOINs
            pred = db.scalar(select(Prediction).options(
                joinedload(Prediction.entity)
            ).where(
                Prediction.prediction_id == prediction_id
            ).limit(1))

            if not pred:
                return "Error", dbc.Alert("Prediction not found", color="danger"), None

            # Entity is already loaded via eager loading
            entity = pred.entity
            entity_name = entity.entity_name if entity else pred.entity_id

            # Get predicted direction
            probs = _ensure_dict(pred.direction_probabilities, {})
            direction = direction_from_probabilities(probs, "unknown")

            simulation = _load_latest_simulation(db, prediction_id)
            performance, sync_trigger = _resolve_performance(db, pred, entity, prediction_id, load_performance)

            _ensure_dict(pred.expected_return, {})

            title = _build_modal_title(pred, entity, entity_name, direction)
            body = dbc.Container([
                _build_overview_row(pred, direction),

                # Live Performance Section
                _build_performance_section(performance, pred, load_performance, live_pending),

                # Exit Strategy Section (Stop Loss & Take Profit, if available)
                _build_exit_strategy_section(simulation, performance),

                # Simulation Section (if available)
                _build_simulation_section(simulation, portfolio_capital, currency, risk_adjustment),

                # Direction Probabilities
                _build_direction_probabilities_section(probs),

                # News and Drivers
                dbc.Row([
                    dbc.Col([_build_news_section(db, pred)], width=12, md=7),
                    dbc.Col([_build_drivers_section(pred)], width=12, md=5)
                ]),

                # Model Info
                _build_model_info_section(pred)
            ], fluid=True, className="live-pending" if live_pending else None)

            return title, body, sync_trigger

    except Exception as e:
        logger.error(f"Error loading prediction details: {e}", exc_info=True)
        return "Error", dbc.Alert("The prediction details could not be loaded. See the server logs.", color="danger"), None


def create_prediction_modal():
    """Create the prediction details modal component

    Returns:
        dbc.Modal component that can be added to any layout
    """
    return dbc.Modal([
        dbc.ModalHeader([
            dbc.ModalTitle(id="prediction-modal-title"),
            html.Div([
                dbc.Button(icon("refresh-cw"), id="refresh-prediction-detail",
                          size="sm", color="light", outline=True,
                          className="me-2", title="Refresh live data"),
                dbc.Button(icon("image-down"), id="export-prediction-a4-png",
                          size="sm", color="primary", outline=True,
                          title="Export as DIN A4 PNG", n_clicks=0)
            ], className="d-flex ms-3")
        ], className="d-flex align-items-center"),
        # Filled by the portfolio tab
        html.Div(id="prediction-portfolio"),
        dbc.ModalBody(id="prediction-modal-body", className="prediction-modal-body-scroll"),
        dbc.ModalFooter(
            dbc.Button("Close", id="close-prediction-modal", color="secondary", className="ms-auto", n_clicks=0)
        )
    ], id="prediction-modal", size="xl", is_open=False, backdrop=True, centered=True)
