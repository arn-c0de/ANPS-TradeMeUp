"""Prediction dialog: performance since the prediction and at the end of the horizon."""

import logging
import math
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

logger = logging.getLogger(__name__)


def format_volatility(volatility: float | None) -> str:
    """Daily volatility, or a dash while there are too few trading days."""
    return f"{volatility:.1f}%" if volatility is not None and math.isfinite(volatility) else "-"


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
    from src.services.market_data import market_data

    # Get direction from prediction
    probs = _ensure_dict(pred.direction_probabilities, {})
    predicted_direction = direction_from_probabilities(probs, "flat")

    # Initialize variables
    ticker = entity.entity_id if entity else None
    current_price = 0
    prediction_price = 0
    high_since = 0
    low_since = 0
    volatility = None
    return_24h = None
    currency = None
    price_24h_ago = 0  # Add tracking for 24h ago price

    logger.info(f"_format_saved_performance for ticker: {ticker}, load_live_prices: {load_live_prices}")

    # Only load live prices if explicitly requested (slow operation)
    if ticker and load_live_prices:
        try:
            # Calculate days since prediction (use timezone-aware datetime)
            days_since = (datetime.now(UTC) - pred.timestamp).days if pred.timestamp else 0
            logger.info(f"   Days since prediction: {days_since}")

            # Get historical data since prediction
            period_days = max(days_since + 5, 7)
            if period_days <= 7:
                period = "7d"
            elif period_days <= 30:
                period = "1mo"
            elif period_days <= 90:
                period = "3mo"
            elif period_days <= 365:
                period = "1y"
            else:
                period = "5y"

            logger.info(f"   Fetching historical data: period={period}")
            hist_data = market_data.get_historical_data(ticker, period=period, interval="1d")

            if hist_data is not None and len(hist_data) > 0:
                price_24h_ago = previous_close(hist_data) or 0
                hist_data = hist_data.dropna(subset=['Close'])

            if hist_data is not None and len(hist_data) > 0:
                logger.info(f"   Got {len(hist_data)} days of historical data")

                # Entry is the last close at or before the prediction, found
                # exactly as in the performance service. Comparing calendar
                # dates took the close of a session that had not happened yet
                # for predictions made in the US evening (early UTC morning),
                # and the result was then saved over the service's value.
                hist_index = hist_data.index
                if getattr(hist_index, "tz", None) is not None:
                    hist_index = hist_index.tz_convert("UTC").tz_localize(None)
                predicted_at = getattr(pred, "created_at", None) or pred.timestamp or datetime.now(UTC)
                if predicted_at.tzinfo:
                    predicted_at = predicted_at.astimezone(UTC).replace(tzinfo=None)
                entry_idx = hist_index.get_indexer([predicted_at], method='pad')[0]
                hist_data_filtered = hist_data.iloc[max(entry_idx, 0):]

                if len(hist_data_filtered) > 0:
                    logger.info(f"   Found {len(hist_data_filtered)} days since prediction")
                    prediction_price = hist_data_filtered.iloc[0]['Close']

                    # Use the latest available close price (could be from today or yesterday)
                    current_price = hist_data_filtered.iloc[-1]['Close']

                    if len(hist_data_filtered) > 1:
                        returns = hist_data_filtered['Close'].pct_change().dropna()
                        # The deviation of a single return is undefined (NaN)
                        volatility = returns.std() * 100 if len(returns) > 1 else None

                    logger.info(f"   Entry: {format_price(prediction_price)}, Current: {format_price(current_price)}")
                else:
                    # Not traded since the prediction, so nothing has moved yet
                    logger.info("   No trading day since the prediction")
                    last_close = hist_data.iloc[-1]['Close']
                    prediction_price = current_price = last_close

                # Calculate 24h return - use the last 2 days of ALL historical data
                if price_24h_ago > 0:
                    price_today = hist_data.iloc[-1]['Close']
                    return_24h = ((price_today - price_24h_ago) / price_24h_ago) * 100
                    logger.info(f"   24h return: {return_24h:+.2f}% (from ${price_24h_ago:.2f} to ${price_today:.2f})")
                else:
                    logger.info("   24h return: Only 1 day of data available")

                # Try to get real-time current price (more accurate than historical close)
                try:
                    live_price_data = market_data.get_live_price(ticker)
                    if live_price_data:
                        # Support multiple provider key names for compatibility
                        live_current_price = live_price_data.get('price') or live_price_data.get('current_price') or live_price_data.get('currentPrice')
                        if live_current_price and live_current_price > 0:
                            logger.info(f"   Got live price: ${live_current_price:.2f} (vs historical ${current_price:.2f})")
                            current_price = live_current_price
                            currency = live_price_data.get('currency')

                            # Recalculate 24h return with live current price
                            if price_24h_ago > 0:
                                return_24h = ((current_price - price_24h_ago) / price_24h_ago) * 100
                                logger.info(f"   Updated 24h return with live price: {return_24h:+.2f}%")
                except Exception as live_error:
                    logger.debug(f"   Could not get live price: {live_error}")
                low_since, high_since = range_since(
                    hist_data_filtered if len(hist_data_filtered) else hist_data.iloc[-1:], current_price)
            else:
                logger.warning(f"   No historical data available for {ticker}")

        except Exception as e:
            logger.error(f"Error getting price data for {ticker}: {e}")
            logger.exception(e)
    elif ticker and not load_live_prices:
        logger.info("   Skipping live price data for fast loading")

    # Calculate days since prediction (use timezone-aware datetime)
    days_since = (datetime.now(UTC) - pred.timestamp).days if pred.timestamp else 0

    # Calculate actual return from live prices if available, otherwise use saved data
    actual_return_pct = 0
    if prediction_price > 0 and current_price > 0:
        actual_return_pct = ((current_price - prediction_price) / prediction_price) * 100
        logger.info(f"   Calculated return: {actual_return_pct:+.2f}%")
    else:
        # Fallback to saved outcome - already stored as percentage
        actual_return_pct = outcome.actual_return or 0
        logger.info(f"   Using saved return: {actual_return_pct:+.2f}%")

    # Recalculate actual direction from current return. Shared with the agents
    # and the performance service so the popup cannot disagree with the numbers
    # shown elsewhere - it used a 0.001% flat band, which made a correct "flat"
    # prediction essentially unreachable.
    actual_direction = get_actual_direction(actual_return_pct, pred)

    # Recalculate if prediction is correct
    # Same rule as the stored score, so the popup cannot contradict it
    is_correct = direction_was_correct(pred, actual_return_pct)
    strategy_result = "Correct" if is_correct else "Wrong"

    return {
        'total_return_pct': actual_return_pct,
        'expected_return_pct': get_expected_return_pct(pred),
        'within_confidence_interval': is_within_return_interval(pred, actual_return_pct),
        'is_correct': is_correct,
        'strategy_result': strategy_result,
        'return_24h_pct': return_24h,
        'days_since_prediction': days_since,
        'prediction_price': prediction_price,
        'current_price': current_price,
        'currency': currency,
        'price_24h_ago': price_24h_ago,
        'high_since_prediction': high_since,
        'low_since_prediction': low_since,
        'volatility': volatility,
        'predicted_direction': predicted_direction,
        'actual_direction': actual_direction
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
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(return_text, className=f"text-{return_color} text-center mb-0"),
                                    html.Small("Return", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color=return_color, outline=True)
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(result_icon, className="text-center mb-0"),
                                    html.Small(result_text, className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(day_text, className=f"{day_color} text-center mb-0"),
                                    html.Small("24h", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(f"{performance['days_since_prediction']}d", className="text-center mb-0"),
                                    html.Small("Days", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3)
                    ], className="mb-2"),
                    _build_price_line(performance, pred, text_color, live_pending)
                ], className="py-2")
            ], className="mb-2")
        ], width=12)
    ], className="mb-2")
