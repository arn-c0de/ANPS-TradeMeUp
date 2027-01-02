"""Statistics tab: index trends and predictions of one stock."""

import json
import logging
from pathlib import Path

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from src.gui.utils.company_logos import company_logo
from src.gui.utils.icons import direction_icon, icon_text
from src.gui.utils.price_format import currency_of_quote, format_price, percent_change
from src.gui.utils.time_format import local_time
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome

from .utils import LOAD_FAILED_TEXT

logger = logging.getLogger(__name__)


# Index trends

def _load_index_constituents() -> dict:
    """Load config/index_constituents.json from the project root."""
    # Go up 4 levels: statistics -> tabs -> gui -> src -> project root
    project_root = Path(__file__).resolve().parents[4]
    config_path = project_root / "config" / "index_constituents.json"
    with open(config_path) as f:
        return json.load(f)


def _index_monthly_trend(market_provider, index_symbol: str) -> float | None:
    """Change of the index over the last month in percent, None if it is unknown."""
    try:
        index_df = market_provider.get_historical_data(index_symbol, period="1mo")
        closes = index_df["Close"].dropna() if index_df is not None else ()
        if len(closes) < 2 or not closes.iloc[0]:
            return None
        return float((closes.iloc[-1] / closes.iloc[0] - 1) * 100)
    except Exception as exc:
        logger.warning("No monthly trend for %s (%s)", index_symbol, type(exc).__name__)
        return None


def _tracked_stocks_for_index(index_data: dict, pred_counts: dict) -> list:
    """Find stocks from an index that have predictions; entity ids are tickers."""
    return [
        {"symbol": symbol, "entity_id": symbol, "pred_count": pred_counts[symbol]}
        for symbol in index_data["top_stocks"]
        if symbol in pred_counts
    ]


def _index_card(index_name: str, change_pct: float | None, tracked_stocks: list) -> dbc.Card:
    """Build the card for one index with its tracked stock buttons."""
    change_text, text_color = percent_change(change_pct, missing="No data")
    trend_color = text_color.removeprefix("text-").replace("muted", "secondary")
    trend_icon = {"success": "trending-up", "danger": "trending-down"}.get(trend_color, "arrow-right")
    stock_buttons = [
        dbc.Button(
            html.Span([company_logo(stock["symbol"]), html.Span(f"{stock['symbol']} ({stock['pred_count']})")],
                      className="company-label"),
            id={"type": "stock-pred-btn", "index": stock["symbol"]},
            size="sm",
            color="primary",
            outline=True
        )
        for stock in tracked_stocks[:20]  # Limit to 20 stocks
    ]
    return dbc.Card([
        dbc.CardHeader([
            html.Div([
                html.H6(icon_text(trend_icon, index_name), className="mb-0"),
                dbc.Badge(
                    f"{change_text} (30d)",
                    color=trend_color,
                    className="ms-2"
                )
            ], className="d-flex align-items-center justify-content-between")
        ]),
        dbc.CardBody([
            html.P(f"{len(tracked_stocks)} tracked stocks with predictions", className="text-muted small mb-2"),
            html.Div(stock_buttons, className="chip-list")
        ], className="pt-0")
    ], className="index-card")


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

        # Only indices that are actually shown cost a price lookup
        shown = [(name, data["index_symbol"], stocks) for name, data in indices.items()
                 if (stocks := _tracked_stocks_for_index(data, pred_counts))]
        market_data.warm_up([symbol for _, symbol, _ in shown], period="1mo", quotes=False)
        index_displays = [
            _index_card(name, _index_monthly_trend(market_data, symbol), stocks)
            for name, symbol, stocks in shown
        ]

        if not index_displays:
            return html.P("No tracked stocks found in major indices", className="text-muted text-center")

        return html.Div(index_displays, className="index-grid")
    except Exception as e:
        logger.error(f"Error loading index trends: {e}", exc_info=True)
        return html.P(LOAD_FAILED_TEXT, className="text-danger")


# Stock predictions detail (modal)

def _horizon_badge(outcome) -> dbc.Badge:
    """Whether the time the prediction was made for is over, and how it turned out."""
    if outcome.horizon_resolved_at:
        if outcome.horizon_correct is None or outcome.horizon_return is None:
            return dbc.Badge("Ended", color="secondary")
        result, color = ("Right", "success") if outcome.horizon_correct else ("Wrong", "danger")
        return dbc.Badge(f"{result}: {percent_change(outcome.horizon_return)[0]} at the end", color=color)
    return dbc.Badge("Running", color="success")


def _prediction_card(pred, perf_data: dict, outcome) -> dbc.Card:
    """Build the card for one prediction in the stock predictions modal."""
    return_text, text_color = percent_change(perf_data.get('total_return_pct', 0))
    return_color = text_color.removeprefix("text-").replace("muted", "secondary")

    return dbc.Card([
        dbc.CardHeader([
            html.Div([
                html.Span([
                    _horizon_badge(outcome),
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
                        f"{return_text} since entry",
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
                    html.H6(format_price(perf_data.get('prediction_price') or None, currency_of_quote(perf_data.get("currency"))))
                ], width=3),
                dbc.Col([
                    html.Small("Current Price", className="text-muted"),
                    html.H6(format_price(perf_data.get('current_price') or None, currency_of_quote(perf_data.get("currency"))))
                ], width=3),
                dbc.Col([
                    html.Small("Direction", className="text-muted"),
                    html.H6([direction_icon(pred.predicted_direction), " ", pred.predicted_direction.upper()])
                ], width=3),
                dbc.Col([
                    html.Small("Created", className="text-muted"),
                    html.H6(local_time(pred.created_at).strftime("%Y-%m-%d %H:%M"))
                ], width=3)
            ])
        ])
    ], className="mb-3")


def _stock_summary_card(total: int, avg_confidence: float, entity: Entity) -> dbc.Card:
    """Build the summary card shown above the prediction list."""
    return dbc.Card([
        dbc.CardBody([
            dbc.Row([
                dbc.Col([
                    html.H4(total, className="mb-0"),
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
    from src.gui.helpers.prediction_details.performance import _format_saved_performance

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

            # Over all predictions, not only the five that are listed
            total, avg_confidence = db.execute(select(
                func.count(), func.avg(Prediction.confidence)
            ).where(Prediction.entity_id == entity.entity_id)).one()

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

                    pred_cards.append(_prediction_card(pred, perf_data, outcome))
                except Exception as e:
                    # Skip predictions that cause errors
                    logger.error(f"Error processing prediction {pred.prediction_id}: {e}")
                    continue

            if not pred_cards:
                return f"{stock_symbol} - No Data", html.P("No performance data available", className="text-muted")

            body = html.Div([
                _stock_summary_card(total, avg_confidence or 0, entity),
                html.H5("Latest Predictions", className="mt-3 mb-3"),
                html.Div(pred_cards, style={"maxHeight": "600px", "overflowY": "auto"})
            ])

            return f"{stock_symbol} - {total} Predictions", body
    except Exception as e:
        logger.error(f"Error loading stock predictions for {stock_symbol}: {e}", exc_info=True)
        return "Error", html.P(LOAD_FAILED_TEXT, className="text-danger")
