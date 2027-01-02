"""Prediction dialog: performance since the prediction and at the end of the horizon."""

import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy.orm import Session

from src.gui.utils.icons import icon, icon_text
from src.gui.utils.price_format import (
    currency_of_quote,
    format_change,
    format_price,
    percent_change,
)
from src.gui.utils.time_format import local_time
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.services.prediction_performance_service import (
    entry_index,
    prediction_performance_service,
    previous_close,
    range_since,
)
from src.utils.json_helpers import ensure_dict as _ensure_dict
from src.utils.prediction_math import (
    direction_from_probabilities,
    direction_was_correct,
    get_actual_direction,
    get_expected_return_pct,
    is_within_return_interval,
)

from .tiles import value_tile

logger = logging.getLogger(__name__)


def format_volatility(volatility: float | None) -> str:
    """Daily volatility, or a dash while there are too few trading days."""
    return f"{volatility:.1f}%" if volatility is not None and math.isfinite(volatility) else "-"


@dataclass
class _LivePrices:
    """Prices since a prediction; zero or None as long as they are not loaded."""
    current: float = 0
    entry: float = 0
    high: float = 0
    low: float = 0
    day_ago: float = 0
    return_24h: float | None = None
    volatility: float | None = None
    currency: str | None = None


def _load_live_prices(ticker: str, pred: Prediction) -> _LivePrices:
    """Prices from the market-data provider (slow). What was found before an error is kept."""
    from src.services.market_data import market_data, period_covering

    prices = _LivePrices()
    try:
        period = period_covering(max(_days_since(pred) + 5, 7))
        logger.info(f"   Fetching historical data: period={period}")
        bars = market_data.get_historical_data(ticker, period=period, interval="1d")
        if bars is not None and len(bars) > 0:
            prices.day_ago = previous_close(bars) or 0
            bars = bars.dropna(subset=['Close'])
        if bars is None or len(bars) == 0:
            logger.warning(f"   No historical data available for {ticker}")
            return prices

        # The entry is found exactly as in the performance service. Comparing
        # calendar dates took the close of a session that had not happened yet
        # for predictions made in the US evening (early UTC morning),
        # and the result was then saved over the service's value.
        predicted_at = getattr(pred, "created_at", None) or pred.timestamp or datetime.now(UTC)
        since = bars.iloc[max(entry_index(bars, predicted_at), 0):]
        prices.entry = since.iloc[0]['Close']
        prices.current = since.iloc[-1]['Close']
        if len(since) > 1:
            returns = since['Close'].pct_change().dropna()
            # The deviation of a single return is undefined (NaN)
            prices.volatility = returns.std() * 100 if len(returns) > 1 else None
        if prices.day_ago > 0:
            prices.return_24h = (bars.iloc[-1]['Close'] - prices.day_ago) / prices.day_ago * 100

        _use_live_quote(prices, market_data, ticker)
        prices.low, prices.high = range_since(since, prices.current)
    except Exception as e:
        logger.exception(f"Error getting price data for {ticker}: {e}")
    return prices


def _use_live_quote(prices: _LivePrices, market_data, ticker: str) -> None:
    """Replace the last close with the live price, which is more accurate."""
    try:
        quote = market_data.get_live_price(ticker)
        # Support multiple provider key names for compatibility
        price = quote and (quote.get('price') or quote.get('current_price') or quote.get('currentPrice'))
        if price and price > 0:
            prices.current = price
            prices.currency = quote.get('currency')
            if prices.day_ago > 0:
                prices.return_24h = (price - prices.day_ago) / prices.day_ago * 100
    except Exception as live_error:
        logger.debug(f"   Could not get live price: {live_error}")


def _days_since(pred: Prediction) -> int:
    return (datetime.now(UTC) - pred.timestamp).days if pred.timestamp else 0


def _format_saved_performance(pred, entity, outcome, load_live_prices=False):
    """Format saved PredictionOutcome for display

    Args:
        pred: Prediction object
        entity: Entity object
        outcome: PredictionOutcome object from database
        load_live_prices: Whether to load live prices (slow) or use only saved data (fast)

    Returns:
        dict: Performance data in same format as prediction_performance_service
    """
    ticker = entity.entity_id if entity else None
    logger.info(f"_format_saved_performance for ticker: {ticker}, load_live_prices: {load_live_prices}")
    prices = _load_live_prices(ticker, pred) if ticker and load_live_prices else _LivePrices()

    if prices.entry > 0 and prices.current > 0:
        actual_return_pct = ((prices.current - prices.entry) / prices.entry) * 100
    else:
        # Fallback to saved outcome - already stored as percentage
        actual_return_pct = outcome.actual_return or 0

    # Same rule as the stored score, so the popup cannot contradict it
    is_correct = direction_was_correct(pred, actual_return_pct)

    return {
        'total_return_pct': actual_return_pct,
        'expected_return_pct': get_expected_return_pct(pred),
        'within_confidence_interval': is_within_return_interval(pred, actual_return_pct),
        'is_correct': is_correct,
        'strategy_result': "Correct" if is_correct else "Wrong",
        'return_24h_pct': prices.return_24h,
        'days_since_prediction': _days_since(pred),
        'prediction_price': prices.entry,
        'current_price': prices.current,
        'currency': prices.currency,
        'price_24h_ago': prices.day_ago,
        'high_since_prediction': prices.high,
        'low_since_prediction': prices.low,
        'volatility': prices.volatility,
        'predicted_direction': direction_from_probabilities(_ensure_dict(pred.direction_probabilities, {}), "flat"),
        # Shared with the agents and the performance service so the popup cannot
        # disagree with the numbers shown elsewhere - it used a 0.001% flat band,
        # which made a correct "flat" prediction essentially unreachable.
        'actual_direction': get_actual_direction(actual_return_pct, pred)
    }


def _save_performance(db: Session, prediction_id, performance: dict, label: str) -> dict | None:
    """Persist performance data for a prediction.

    Args:
        db: Active database session
        prediction_id: UUID of the prediction
        performance: Performance data dict to save
        label: Short description used in log messages ("updated" or "new")

    Returns:
        A sync trigger dict to notify the UI on success, or None on failure.
    """
    try:
        logger.info(f"Saving {label} performance to database")
        if not prediction_performance_service.save_prediction_performance(
            prediction_id, performance, db
        ):
            return None
        db.commit()
        tr = performance.get('total_return_pct')
        logger.info(f"Saved {label} performance: {tr:.2f}%" if tr is not None else f"Saved {label} performance: N/A")
        # Notify UI to refresh predictions table
        return {"prediction_id": prediction_id, "ts": datetime.now(UTC).isoformat()}
    except Exception as save_error:
        logger.warning(f"Could not save {label} performance: {save_error}")
        db.rollback()
        return None


def _resolve_performance(db: Session, pred: Prediction, entity: Entity | None,
                         prediction_id, load_performance: bool) -> tuple[dict | None, dict | None]:
    """Resolve performance data for a prediction.

    Prefers a saved PredictionOutcome (fast). Live prices are only fetched when
    load_performance is True; freshly fetched data is written back to the
    database, in which case a sync trigger is returned so the UI can refresh.

    Returns:
        Tuple of (performance dict or None, sync_trigger dict or None)
    """
    # Note: pred.outcome is a list due to backref, so we take first element if exists
    saved_outcome = pred.outcome[0] if hasattr(pred, 'outcome') and pred.outcome else None

    logger.info(f"Checking saved performance for {prediction_id}")
    logger.info(f"   Found outcome: {saved_outcome is not None}")
    if saved_outcome:
        logger.info(f"   Actual return: {saved_outcome.actual_return}")
        logger.info(f"   Direction correct: {saved_outcome.direction_correct}")
        logger.info(f"   Timestamp: {saved_outcome.evaluation_timestamp}")

    performance = None
    sync_trigger = None

    if saved_outcome and saved_outcome.actual_return is not None:
        # Use saved performance data; only fetch live prices if explicitly requested
        try:
            logger.info(f"Using saved performance for modal (load_live_prices={load_performance})")
            performance = _format_saved_performance(pred, entity, saved_outcome, load_live_prices=load_performance)
            # If we loaded live prices, save them back to the database
            # Without a price the return is the stored one; saving it again
            # would only stamp old data as fresh
            if load_performance and performance and performance.get('current_price'):
                sync_trigger = _save_performance(db, prediction_id, performance, label="updated")
        except Exception as e:
            logger.warning(f"Could not format saved performance: {e}")
    elif load_performance:
        # Load live performance (and save it)
        try:
            logger.info("Loading live performance (load_performance=True)")
            performance = prediction_performance_service.get_prediction_performance(pred, entity)
            if performance:
                sync_trigger = _save_performance(db, prediction_id, performance, label="new")
        except Exception as e:
            logger.warning(f"Could not load performance: {e}")
    else:
        logger.info("No saved performance and load_performance=False")

    return performance, sync_trigger


def _build_horizon_result(pred: Prediction):
    """Result at the end of the prediction's horizon, which the scoring uses."""
    outcome = pred.outcome[0] if pred.outcome else None
    if outcome is None or outcome.horizon_return is None:
        return html.Small(f"Result after {pred.horizon}: still open",
                          className="text-muted d-block mb-2")
    return html.Small([
        html.Strong(f"Result after {pred.horizon}: "),
        html.Span(f"{outcome.horizon_return:+.2f}% "),
        icon("circle-check", "text-success me-1") if outcome.horizon_correct
        else icon("circle-x", "text-danger me-1"),
        html.Span(f"({local_time(outcome.horizon_resolved_at):%Y-%m-%d})", className="text-muted"),
    ], className="d-block mb-2")


def _build_price_line(performance: dict, pred: Prediction, color: str, live_pending: bool = False) -> html.Div:
    """Entry and current price, high, low and volatility since the prediction."""
    entry, now = performance.get('prediction_price'), performance.get('current_price')
    # Without live prices the saved figures come with prices of zero
    if live_pending:
        return html.Small("Loading current prices...", className="text-muted", role="status")
    if not entry or not now:
        return html.Small("Current prices are not available", className="text-muted")
    prefix = currency_of_quote(performance.get('currency'))
    created = f" ({local_time(pred.timestamp):%Y-%m-%d %H:%M})" if pred.timestamp else ""
    return dbc.Row([
        dbc.Col(html.Small([
            html.Strong("Entry: "), format_price(entry, prefix), html.Span(created, className="text-muted"),
            icon("arrow-right", "mx-1 text-muted"),
            html.Strong("Now: "), html.Span(f"{format_price(now, prefix)} ({format_change(now - entry, now)})", className=color),
        ]), width=12, md=6),
        dbc.Col(html.Small([
            html.Strong("Range: "),
            f"{format_price(performance.get('low_since_prediction') or None, prefix)} - {format_price(performance.get('high_since_prediction') or None, prefix)} | ",
            html.Strong("Vol: "), format_volatility(performance.get('volatility')),
        ]), width=12, md=6),
    ])


def _build_performance_section(performance: dict | None, pred: Prediction, load_performance: bool,
                               live_pending: bool = False):
    """Build the live performance section (metrics row + entry/current prices).

    Falls back to an info alert when performance data is unavailable or
    has not been loaded yet.
    """
    if not performance:
        if live_pending:
            return dbc.Alert(html.Small("Loading live performance...", role="status"), color="light", className="mb-2 py-2")
        if load_performance:
            # Performance was requested but not available
            return dbc.Alert(
                html.Small(icon_text("triangle-alert", "Performance data not available for this entity (may not be a tradable stock)")),
                color="info", className="mb-2 py-2"
            )
        # Performance not yet loaded
        return dbc.Alert([
            html.Small([
                icon("info", "me-1"), "Live performance data not loaded. ",
                html.Strong("Use the refresh button above to load it.")
            ])
        ], color="light", className="mb-2 py-2")

    return_text, text_color = percent_change(performance['total_return_pct'])
    return_color = text_color.removeprefix("text-").replace("muted", "secondary")
    # Only live prices tell the change of the last day
    day_text, day_color = ("-", "text-muted") if live_pending else percent_change(performance['return_24h_pct'])
    # As in the table: before the price has moved, no call is wrong yet
    if text_color == "text-muted":
        result_icon, result_text = "—", "Not moved yet"
    else:
        result_icon = icon("circle-check", "text-success") if performance['is_correct'] else icon("circle-x", "text-danger")
        result_text = performance['strategy_result']

    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader(html.Div(icon_text("chart-column", "Live Performance"), style={"fontWeight": "bold"}), className="py-1"),
                dbc.CardBody([
                    _build_horizon_result(pred),
                    dbc.Row([
                        value_tile("Return", return_text, f"text-{return_color}", color=return_color, outline=True),
                        value_tile(result_text, result_icon),
                        value_tile("24h", day_text, day_color),
                        value_tile("Days", f"{performance['days_since_prediction']}d"),
                    ], className="mb-2"),
                    _build_price_line(performance, pred, text_color, live_pending)
                ], className="py-2")
            ], className="mb-2")
        ], width=12)
    ], className="mb-2")
