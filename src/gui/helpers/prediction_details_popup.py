"""
Prediction Details Popup - Centralized Modal for Prediction Details

This module provides a shared popup/modal component for displaying detailed
prediction information. It can be used by multiple tabs (predictions, simulations, etc.)
"""

import logging
import math
from datetime import UTC, datetime

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import and_, desc, select
from sqlalchemy.orm import Session, defer, joinedload

from src.gui.utils.company_logos import company_logo
from src.gui.utils.icons import direction_icon, icon, icon_text
from src.gui.utils.price_format import format_price
from src.models.analysis import ImpactScore
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation
from src.services.prediction_performance_service import prediction_performance_service
from src.utils.json_helpers import ensure_dict as _ensure_dict
from src.utils.json_helpers import ensure_list as _ensure_list
from src.utils.prediction_math import (
    direction_from_probabilities,
    direction_was_correct,
    get_actual_direction,
    get_expected_return_pct,
    is_within_return_interval,
)
from src.utils.urls import public_web_link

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
    volatility = 0
    return_24h = 0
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

                    high_since = hist_data_filtered['High'].max()
                    low_since = hist_data_filtered['Low'].min()

                    if len(hist_data_filtered) > 1:
                        returns = hist_data_filtered['Close'].pct_change().dropna()
                        # The deviation of a single return is undefined (NaN)
                        volatility = returns.std() * 100 if len(returns) > 1 else None

                    logger.info(f"   Entry: {format_price(prediction_price)}, Current: {format_price(current_price)}")
                    logger.info(f"   High: {format_price(high_since)}, Low: {format_price(low_since)}")
                else:
                    # Not traded since the prediction, so nothing has moved yet
                    logger.info("   No trading day since the prediction")
                    last_close = hist_data.iloc[-1]['Close']
                    prediction_price = current_price = last_close
                    high_since = low_since = last_close

                # Calculate 24h return - use the last 2 days of ALL historical data
                if len(hist_data) >= 2:
                    # Get yesterday's close and today's (or latest) close
                    price_24h_ago = hist_data.iloc[-2]['Close']
                    price_today = hist_data.iloc[-1]['Close']
                    return_24h = ((price_today - price_24h_ago) / price_24h_ago) * 100
                    logger.info(f"   24h return: {return_24h:+.2f}% (from ${price_24h_ago:.2f} to ${price_today:.2f})")
                elif len(hist_data) == 1:
                    # Only one day of data available
                    price_24h_ago = hist_data.iloc[0]['Close']
                    return_24h = 0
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

                            # Recalculate 24h return with live current price
                            if price_24h_ago > 0:
                                return_24h = ((current_price - price_24h_ago) / price_24h_ago) * 100
                                logger.info(f"   Updated 24h return with live price: {return_24h:+.2f}%")
                except Exception as live_error:
                    logger.debug(f"   Could not get live price: {live_error}")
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
    actual_direction = get_actual_direction(actual_return_pct)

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


def _load_latest_simulation(db: Session, prediction_id) -> TradingSimulation | None:
    """Load the most recent trading simulation for a prediction, if any."""
    simulation = db.scalar(select(TradingSimulation).where(
        TradingSimulation.prediction_id == prediction_id
    ).order_by(desc(TradingSimulation.created_at)).limit(1))

    logger.info(f"Checking simulation for {prediction_id}")
    logger.info(f"   Found simulation: {simulation is not None}")
    return simulation


def _build_modal_title(pred: Prediction, entity: Entity | None, entity_name: str,
                       direction: str) -> html.Div:
    """Build the modal title with a clickable chart button for the entity."""
    # Use entity_id (ticker) in button index, show entity_name as text
    ticker_symbol = entity.entity_id if entity else pred.entity_id
    return html.Div([
        html.Span(direction_icon(direction), className="me-2"),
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
        html.Span(f"{direction.upper()} prediction", className="text-muted ms-2 small")
    ], className="d-flex align-items-center")


def _build_news_section(db: Session, pred: Prediction):
    """Build the related news card (or a warning alert if no news is linked)."""
    news_ids = _ensure_list(pred.related_news_ids, [])
    if not news_ids:
        return dbc.Alert("No related news found", color="warning")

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
                html.Span(raw_news.published_at.strftime("%Y-%m-%d %H:%M") if raw_news and raw_news.published_at else "Unknown")
            ], className="d-block mb-2"),
            html.Small(raw_news.full_text[:300] + "..." if raw_news and raw_news.full_text and len(raw_news.full_text) > 300
                   else raw_news.full_text if raw_news and raw_news.full_text else "No content available",
                   className="text-muted d-block", style={"maxHeight": "120px", "overflowY": "auto"}),
            html.Hr(className="my-2") if processed else None,
            html.Small([
                html.Strong("Sentiment: "),
                html.Span(f"Overall {_ensure_dict(processed.sentiment, {}).get('overall', 0):.2f}",
                         className="text-success" if processed and _ensure_dict(processed.sentiment, {}).get('overall', 0) > 0 else "text-danger"),
                " | ",
                html.Strong("Confidence: "),
                html.Span(f"{_ensure_dict(processed.sentiment, {}).get('confidence', 0):.2f}",
                         className="text-info"),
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
                        html.Td(d.get('driver', 'Unknown')),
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
        html.Span(f"({outcome.horizon_resolved_at:%Y-%m-%d})", className="text-muted"),
    ], className="d-block mb-2")


def _build_performance_section(performance: dict | None, pred: Prediction, load_performance: bool):
    """Build the live performance section (metrics row + entry/current prices).

    Falls back to an info alert when performance data is unavailable or
    has not been loaded yet.
    """
    if not performance:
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

    total_return = performance['total_return_pct']
    return_color = "success" if total_return > 0 else "danger" if total_return < 0 else "secondary"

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
                                    html.H5(f"{total_return:+.2f}%", className=f"text-{return_color} text-center mb-0"),
                                    html.Small("Return", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color=return_color, outline=True)
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(icon("circle-check", "text-success") if performance['is_correct'] else icon("circle-x", "text-danger"), className="text-center mb-0"),
                                    html.Small(performance['strategy_result'], className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(f"{performance['return_24h_pct']:+.2f}%",
                                           className=f"text-{'success' if performance['return_24h_pct'] > 0 else 'danger' if performance['return_24h_pct'] < 0 else 'secondary'} text-center mb-0"),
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
                    dbc.Row([
                        dbc.Col([
                            html.Small([
                                html.Strong("Entry: "),
                                html.Span(format_price(performance['prediction_price'])),
                                html.Span(f" ({pred.timestamp.strftime('%Y-%m-%d %H:%M')})" if pred.timestamp else "", className="text-muted"),
                                icon("arrow-right", "mx-1 text-muted"),
                                html.Strong("Now: "),
                                html.Span(format_price(performance['current_price']), className=f"text-{return_color}"),
                                html.Span(f" ({performance['timestamp'].strftime('%Y-%m-%d %H:%M')})" if performance.get('timestamp') else "", className="text-muted"),
                                html.Span(f"({format_price(performance['current_price'] - performance['prediction_price'])})", className=f"text-{return_color}")
                            ], className="d-block")
                        ], width=6),
                        dbc.Col([
                            html.Small([
                                html.Strong("Range: "),
                                html.Span(f"{format_price(performance.get('low_since_prediction'))} - {format_price(performance.get('high_since_prediction'))}"),
                                " | ",
                                html.Strong("Vol: "),
                                html.Span(format_volatility(performance.get('volatility')))
                            ], className="d-block")
                        ], width=6)
                    ])
                ], className="py-2")
            ], className="mb-2")
        ], width=12)
    ], className="mb-2")


def _exit_ladder_position_pct(entry_price, current_price, take_profit_price) -> float:
    """Position of current price on the entry → take-profit ladder, in percent.

    0% = entry, 100% = take profit reached. Values are capped at -20% / 120%
    so prices slightly outside the range still render on the visual ladder.
    Returns 50 (midpoint) when the inputs are missing or degenerate.
    """
    if not (entry_price and take_profit_price and current_price):
        return 50
    total_range = abs(take_profit_price - entry_price)
    if total_range <= 0:
        return 50
    if entry_price < take_profit_price:
        # Long position (UP prediction)
        current_pct = ((current_price - entry_price) / total_range) * 100
    else:
        # Short position (DOWN prediction)
        current_pct = ((entry_price - current_price) / total_range) * 100
    # Allow >100% (above TP) and <0% (below entry), capped for display
    return max(-20, min(120, current_pct))


def _build_exit_strategy_section(simulation: TradingSimulation | None, performance: dict | None) -> dbc.Row | None:
    """Build the exit strategy (stop loss & take profit) section.

    Returns None when there is no simulation or no stop loss price.
    """
    if not simulation or simulation.stop_loss_price is None:
        return None

    entry_price = performance.get('prediction_price') if performance else None
    current_price = performance.get('current_price') if performance else None

    # Position in entry → take-profit range (for the visual ladder)
    current_pct = _exit_ladder_position_pct(entry_price, current_price, simulation.take_profit_price)

    # Risk/reward ratio color
    rr_ratio = simulation.risk_reward_ratio or 0
    rr_color = "success" if rr_ratio >= 2.0 else "warning" if rr_ratio >= 1.5 else "danger"

    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader(html.Div(icon_text("target", "Exit Strategy - Stop Loss & Take Profit"), style={"fontWeight": "bold"}), className="py-1"),
                dbc.CardBody([
                    # Method and Risk/Reward
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.Small("Method", className="text-muted d-block"),
                                    dbc.Badge(
                                        (simulation.stop_loss_type or "unknown").replace("_", " ").title(),
                                        color="info",
                                        className="mt-1"
                                    )
                                ], className="py-1 px-2 text-center")
                            ], color="light")
                        ], width=6),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.Small("Risk:Reward", className="text-muted d-block"),
                                    html.H6(
                                        f"1:{rr_ratio:.2f}" if rr_ratio else "N/A",
                                        className=f"text-{rr_color} mb-0 mt-1"
                                    )
                                ], className="py-1 px-2 text-center")
                            ], color="light")
                        ], width=6)
                    ], className="mb-2"),

                    # Stop Loss and Take Profit Side by Side
                    dbc.Row([
                        # Stop Loss
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.Div([
                                        html.Strong(icon_text("octagon-x", "Stop Loss"), className="text-danger d-block mb-2"),
                                        html.Div([
                                            html.Small("Price:", className="text-muted"),
                                            html.Strong(
                                                f" {format_price(simulation.stop_loss_price)}",
                                                className="text-danger"
                                            )
                                        ], className="mb-1"),
                                        html.Div([
                                            html.Small("Distance:", className="text-muted"),
                                            html.Strong(
                                                f" {simulation.stop_loss_pct:.2f}%",
                                                className="text-danger"
                                            )
                                        ])
                                    ])
                                ], className="py-2")
                            ], outline=True, color="danger")
                        ], width=6),

                        # Take Profit
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.Div([
                                        html.Strong(icon_text("circle-check", "Take Profit"), className="text-success d-block mb-2"),
                                        html.Div([
                                            html.Small("Price:", className="text-muted"),
                                            html.Strong(
                                                f" {format_price(simulation.take_profit_price)}",
                                                className="text-success"
                                            )
                                        ], className="mb-1"),
                                        html.Div([
                                            html.Small("Target:", className="text-muted"),
                                            html.Strong(
                                                f" +{simulation.take_profit_pct:.2f}%",
                                                className="text-success"
                                            )
                                        ])
                                    ])
                                ], className="py-2")
                            ], outline=True, color="success")
                        ], width=6)
                    ], className="mb-3"),

                    # Visual Price Ladder
                    html.Div([
                        html.Small("Price Levels:", className="text-muted d-block mb-2"),
                        html.Div([
                            # Take Profit level
                            html.Div([
                                icon("target", "me-1"),
                                html.Small(
                                    f"Take Profit: {format_price(simulation.take_profit_price)}",
                                    className="text-success"
                                )
                            ], className="mb-1"),
                            # Visual progress bar
                            dbc.Progress([
                                dbc.Progress(
                                    value=current_pct,
                                    color="info",
                                    bar=True,
                                    label=f"Current: {format_price(current_price)}" if current_price else "—",
                                    style={"fontSize": "0.7rem"}
                                )
                            ], value=100, color="light", className="mb-1", style={"height": "25px"}),
                            # Entry level
                            html.Div([
                                icon("map-pin", "me-1"),
                                html.Small(
                                    f"Entry: {format_price(entry_price)}",
                                    className="text-info"
                                )
                            ], className="mb-1"),
                            # Stop Loss level
                            html.Div([
                                icon("octagon-x", "me-1"),
                                html.Small(
                                    f"Stop Loss: {format_price(simulation.stop_loss_price)}",
                                    className="text-danger"
                                )
                            ])
                        ], style={
                            "backgroundColor": "var(--surface-3)",
                            "padding": "10px",
                            "borderRadius": "5px"
                        })
                    ], className="mb-2"),

                    # Trailing Stop (if applicable)
                    html.Div([
                        html.Hr(className="my-2"),
                        html.Small([
                            html.Strong(icon_text("refresh-cw", "Trailing Stop: ")),
                            html.Span(
                                f"{format_price(simulation.trailing_stop_price)}" if simulation.trailing_stop_price else "Not activated",
                                className="text-warning" if simulation.trailing_stop_price else "text-muted"
                            )
                        ], className="d-block")
                    ]) if simulation.trailing_stop_price else None

                ], className="py-2")
            ], className="mb-2")
        ], width=12)
    ], className="mb-2")


def _build_simulation_section(simulation: TradingSimulation | None, portfolio_capital: float,
                              currency: str, risk_adjustment: float) -> dbc.Row | None:
    """Build the trading simulation analysis section.

    Includes decision/risk/returns summary, cost breakdown, penny stock info,
    risk components and the position/investment recommendation.
    Returns None when no simulation exists.
    """
    if not simulation:
        return None

    decision = simulation.decision or "hold"
    decision_color = {
        "buy": "success",
        "sell": "danger",
        "hold": "secondary"
    }.get(decision, "secondary")

    # None stays None: a missing score is not a risk of zero
    risk_score = simulation.risk_score
    risk_color = (
        "secondary" if risk_score is None
        else "danger" if risk_score > 0.7 else "warning" if risk_score > 0.4 else "success"
    )

    # Extract penny stock info from metadata
    penny_stock_info = (simulation.simulation_metadata or {}).get("penny_stock_info", {})
    is_penny_stock = penny_stock_info.get("is_penny_stock", False)
    is_ultra_penny = penny_stock_info.get("is_ultra_penny_stock", False)
    cost_method = penny_stock_info.get("cost_method", "standard")
    shares_multiplier = penny_stock_info.get("shares_multiplier", 1.0)

    expected_return = simulation.expected_return_pct or 0
    expected_color = "success" if expected_return > 0 else "danger" if expected_return < 0 else "secondary"

    # Unknown until the first outcome; not the same as a return of 0%
    actual_return = simulation.actual_return_pct
    actual_color = (
        "secondary" if not actual_return else "success" if actual_return > 0 else "danger"
    )

    cost_bps = simulation.transaction_cost_bps or 0
    cost_breakdown = _ensure_dict(simulation.cost_breakdown, {})
    risk_breakdown = _ensure_dict(simulation.risk_breakdown, {})
    sim_metadata = _ensure_dict(simulation.simulation_metadata, {})

    # Extract detailed metrics
    position_info = sim_metadata.get("position_info", {})
    cost_details = sim_metadata.get("cost_details", {})
    constraints = sim_metadata.get("constraints", {})
    market_snapshot = sim_metadata.get("market_snapshot", {})

    # Calculate recommended investment size
    currency_symbol = {"EUR": "€", "USD": "$", "GBP": "£"}.get(currency, currency)
    position_size_pct = position_info.get('position_size_pct', 0)
    base_investment = portfolio_capital * (position_size_pct / 100) if position_size_pct > 0 else 0
    risk_factor = 1.0 - (risk_score * risk_adjustment) if risk_score is not None else 1.0
    recommended_investment = base_investment * risk_factor

    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader(html.Div(icon_text("flask-conical", "Trading Simulation - Complete Analysis"), style={"fontWeight": "bold"}), className="py-1"),
                dbc.CardBody([
                    # Timestamp and Horizon
                    dbc.Row([
                        dbc.Col([
                            html.Small([
                                icon("clock", "me-1"),
                                html.Strong("Simulation Time: ", className="text-muted"),
                                html.Span(
                                    simulation.created_at.strftime("%Y-%m-%d %H:%M:%S") if simulation.created_at else "—",
                                    className="text-info"
                                )
                            ], className="me-3")
                        ], width="auto"),
                        dbc.Col([
                            html.Small([
                                icon("calendar", "me-1"),
                                html.Strong("Horizon: ", className="text-muted"),
                                dbc.Badge(
                                    simulation.horizon if simulation.horizon else "—",
                                    color="secondary",
                                    className="ms-1"
                                )
                            ])
                        ], width="auto")
                    ], className="mb-2"),

                    # Top Row: Decision, Risk Score, Returns
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(dbc.Badge(decision.upper(), color=decision_color, className="px-2"),
                                           className="text-center mb-0"),
                                    html.Small("Decision", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color=decision_color, outline=True)
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(f"{risk_score:.2f}" if risk_score is not None else "—", className=f"text-{risk_color} text-center mb-0"),
                                    html.Small("Risk Score", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(f"{expected_return:+.2f}%", className=f"text-{expected_color} text-center mb-0"),
                                    html.Small("Expected Return", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(f"{actual_return:+.2f}%" if actual_return is not None else "—", className=f"text-{actual_color} text-center mb-0"),
                                    html.Small("Actual Return", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3)
                    ], className="mb-3"),

                    # Show note when simulation was skipped/invalid
                    dbc.Row([
                        dbc.Col([
                            dbc.Alert(sim_metadata.get('note'), color="warning", className="mb-2")
                        ], width=12)
                    ]) if sim_metadata.get('note') else None,

                    # Cost Breakdown Section
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader([
                                    html.Strong(icon_text("coins", "Cost Breakdown ")),
                                    html.Small(f"(Total: {cost_bps:.1f} bps)", className="text-muted")
                                ], className="py-1"),
                                dbc.CardBody([
                                    dbc.Row([
                                        dbc.Col([
                                            html.Small("Commission:", className="text-muted"),
                                            html.Strong(f" {cost_breakdown.get('commission_bps', 0):.2f} bps")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Spread:", className="text-muted"),
                                            html.Strong(f" {cost_breakdown.get('spread_bps', 0):.2f} bps")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Slippage:", className="text-muted"),
                                            html.Strong(f" {cost_breakdown.get('slippage_bps', 0):.2f} bps")
                                        ], width=4)
                                    ], className="mb-2"),
                                    dbc.Row([
                                        dbc.Col([
                                            html.Small("Market Impact:", className="text-muted"),
                                            html.Strong(f" {cost_breakdown.get('market_impact_bps', 0):.2f} bps")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Overnight Financing:", className="text-muted"),
                                            html.Strong(f" {cost_breakdown.get('overnight_cost_bps', 0):.2f} bps")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Borrow Cost:", className="text-muted"),
                                            html.Strong(f" {cost_breakdown.get('borrow_cost_bps', 0):.2f} bps")
                                        ], width=4)
                                    ], className="mb-2"),
                                    dbc.Row([
                                        dbc.Col([
                                            html.Small("Regulatory (SEC/FINRA):", className="text-muted"),
                                            html.Strong(f" {cost_breakdown.get('regulatory_bps', 0):.2f} bps")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Cost Ratio:", className="text-muted"),
                                            html.Strong(f" {cost_details.get('cost_ratio', 0):.2f}",
                                                       className="text-warning" if cost_details.get('cost_ratio', 0) > 0.5 else "")
                                        ], width=4)
                                    ])
                                ], className="py-2")
                            ], color="dark", className="mb-2")
                        ], width=12)
                    ]),

                    # Penny Stock Info Section (if applicable)
                    dbc.Row([
                        dbc.Col([
                            dbc.Alert([
                                html.Div([
                                    html.Strong(
                                        icon_text("gem", "Ultra-Penny Stock Handling: " if is_ultra_penny else "Penny Stock Handling: "),
                                        className="text-info"
                                    ),
                                    html.Span(f"Price ${penny_stock_info.get('price', 0):.6f} - " if is_ultra_penny else f"Price ${penny_stock_info.get('price', 0):.4f} - ", className="text-muted"),
                                    dbc.Badge(
                                        cost_method.replace("_", " ").title(),
                                        color="warning" if is_ultra_penny else "info",
                                        className="ms-2"
                                    ),
                                ]),
                                html.Small([
                                    f"Ultra-cheap stock: Using {shares_multiplier:.0f}x shares ({penny_stock_info.get('shares_used', 0):,} shares) for realistic position sizing. " if is_ultra_penny else "",
                                    "Alternative cost calculation used for low-priced stocks to prevent unrealistic basis point calculations."
                                ], className="d-block mt-2 text-muted")
                            ], color="warning" if is_ultra_penny else "info", className="mb-2")
                        ], width=12)
                    ]) if is_penny_stock else None,

                    # Risk Components Breakdown Section
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader([
                                    html.Strong(icon_text("triangle-alert", "Risk Components ")),
                                    html.Small(f"(Weighted Score: {risk_score:.2f})" if risk_score is not None else "(Weighted Score: N/A)", className=f"text-{risk_color}")
                                ], className="py-1"),
                                dbc.CardBody([
                                    dbc.Row([
                                        dbc.Col([
                                            html.Small("Model Uncertainty:", className="text-muted d-block"),
                                            dbc.Progress(value=risk_breakdown.get('model_uncertainty', 0) * 100,
                                                       color="warning", className="mb-1", style={"height": "12px"}),
                                            html.Small(f"{risk_breakdown.get('model_uncertainty', 0):.3f}", className="text-muted")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Divergence:", className="text-muted d-block"),
                                            dbc.Progress(value=risk_breakdown.get('divergence_magnitude', 0) * 100,
                                                       color="warning", className="mb-1", style={"height": "12px"}),
                                            html.Small(f"{risk_breakdown.get('divergence_magnitude', 0):.3f}", className="text-muted")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Volatility Regime:", className="text-muted d-block"),
                                            dbc.Progress(value=risk_breakdown.get('volatility_regime', 0) * 100,
                                                       color="danger", className="mb-1", style={"height": "12px"}),
                                            html.Small(f"{risk_breakdown.get('volatility_regime', 0):.3f}", className="text-muted")
                                        ], width=4)
                                    ], className="mb-2"),
                                    dbc.Row([
                                        dbc.Col([
                                            html.Small("Liquidity Stress:", className="text-muted d-block"),
                                            dbc.Progress(value=risk_breakdown.get('liquidity_stress', 0) * 100,
                                                       color="info", className="mb-1", style={"height": "12px"}),
                                            html.Small(f"{risk_breakdown.get('liquidity_stress', 0):.3f}", className="text-muted")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Position Concentration:", className="text-muted d-block"),
                                            dbc.Progress(value=risk_breakdown.get('position_concentration', 0) * 100,
                                                       color="warning", className="mb-1", style={"height": "12px"}),
                                            html.Small(f"{risk_breakdown.get('position_concentration', 0):.3f}", className="text-muted")
                                        ], width=4),
                                        dbc.Col([
                                            html.Small("Liquidity Constraint:", className="text-muted d-block"),
                                            dbc.Progress(value=risk_breakdown.get('liquidity_constraint', 0) * 100,
                                                       color="info", className="mb-1", style={"height": "12px"}),
                                            html.Small(f"{risk_breakdown.get('liquidity_constraint', 0):.3f}", className="text-muted")
                                        ], width=4)
                                    ])
                                ], className="py-2")
                            ], color="dark", className="mb-2")
                        ], width=12)
                    ]),

                    # Position & Constraints Section
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader([
                                    html.Strong(icon_text("map-pin", "Position & Investment Recommendation")),
                                    html.Small(f" (Portfolio: {currency_symbol}{portfolio_capital:,.0f})", className="text-muted ms-2")
                                ], className="py-1"),
                                dbc.CardBody([
                                    dbc.Row([
                                        dbc.Col([
                                            html.Small("Position Size:", className="text-muted"),
                                            html.Strong(f" {position_info.get('position_size_pct', 0):.1f}%",
                                                       className="text-info" if constraints.get('position_size_ok', True) else "text-danger")
                                        ], width=3),
                                        dbc.Col([
                                            html.Small("Position Value:", className="text-muted"),
                                            html.Strong(f" ${position_info.get('position_value_usd', 0):,.0f}")
                                        ], width=3),
                                        dbc.Col([
                                            html.Small("Daily Volume:", className="text-muted"),
                                            html.Strong(f" ${market_snapshot.get('volume_usd', 0):,.0f}",
                                                       className="text-info" if constraints.get('liquidity_ok', True) else "text-danger")
                                        ], width=3),
                                        dbc.Col([
                                            html.Small("Constraints:", className="text-muted"),
                                            html.Strong(icon_text("circle-check", "Pass") if not constraints.get('blocked_by', []) else icon_text("triangle-alert", f"{len(constraints.get('blocked_by', []))} violations"),
                                                       className="text-success" if not constraints.get('blocked_by', []) else "text-warning")
                                        ], width=3)
                                    ], className="mb-2"),
                                    # Recommended Investment Row
                                    dbc.Row([
                                        dbc.Col([
                                            dbc.Alert([
                                                html.Div([
                                                    html.H5([
                                                        html.Span(icon_text("coins", "Recommended Investment: "), className="text-muted"),
                                                        html.Strong(f"{currency_symbol}{recommended_investment:,.0f}", className="text-success")
                                                    ], className="mb-2"),
                                                    html.Small([
                                                        f"Base ({position_size_pct:.1f}%): {currency_symbol}{base_investment:,.0f} × Risk Factor ({risk_factor:.3f}) = {currency_symbol}{recommended_investment:,.0f}"
                                                    ], className="text-muted")
                                                ])
                                            ], color="success", className="mb-0")
                                        ], width=12)
                                    ])
                                ], className="py-2")
                            ], color="dark")
                        ], width=12)
                    ])
                ], className="py-2")
            ], className="mb-2")
        ], width=12)
    ], className="mb-2")


def _build_overview_row(pred: Prediction, direction: str) -> dbc.Row:
    """Build the overview row: direction, confidence, expected return, horizon."""
    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardBody([
                    html.H5([direction_icon(direction), f" {direction.upper()}"], className="text-center mb-0"),
                    html.Small("Direction", className="text-center text-muted d-block")
                ], className="py-1 px-2")
            ])
        ], width=3),
        dbc.Col([
            dbc.Card([
                dbc.CardBody([
                    html.H5(f"{pred.confidence:.1%}", className="text-center mb-0"),
                    html.Small("Confidence", className="text-center text-muted d-block")
                ], className="py-1 px-2")
            ])
        ], width=3),
        dbc.Col([
            dbc.Card([
                dbc.CardBody([
                    html.H5(f"{get_expected_return_pct(pred):.2f}%", className="text-center mb-0"),
                    html.Small("Expected Return", className="text-center text-muted d-block")
                ], className="py-1 px-2")
            ])
        ], width=3),
        dbc.Col([
            dbc.Card([
                dbc.CardBody([
                    html.H5(pred.horizon, className="text-center mb-0"),
                    html.Small("Horizon", className="text-center text-muted d-block")
                ], className="py-1 px-2")
            ])
        ], width=3)
    ], className="mb-2")


def _build_direction_probabilities_section(probs: dict) -> dbc.Row:
    """Build the direction probabilities section (up/flat/down progress bars)."""
    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader(html.Div(icon_text("chart-column", "Direction Probabilities"), style={"fontWeight": "bold"}), className="py-1"),
                dbc.CardBody([
                    dbc.Row([
                        dbc.Col([
                            html.Small([direction_icon("up"), " Up"], className="mb-1 d-block"),
                            dbc.Progress(value=probs.get('up', 0) * 100,
                                       color="success", className="mb-2",
                                       style={"height": "18px"},
                                       label=f"{probs.get('up', 0):.1%}")
                        ], width=12),
                        dbc.Col([
                            html.Small([direction_icon("flat"), " Flat"], className="mb-1 d-block"),
                            dbc.Progress(value=probs.get('flat', 0) * 100,
                                       color="warning", className="mb-2",
                                       style={"height": "18px"},
                                       label=f"{probs.get('flat', 0):.1%}")
                        ], width=12),
                        dbc.Col([
                            html.Small([direction_icon("down"), " Down"], className="mb-1 d-block"),
                            dbc.Progress(value=probs.get('down', 0) * 100,
                                       color="danger", className="mb-2",
                                       style={"height": "18px"},
                                       label=f"{probs.get('down', 0):.1%}")
                        ], width=12)
                    ])
                ], className="py-2")
            ])
        ], width=12)
    ], className="mb-2")


def _build_model_info_section(pred: Prediction) -> dbc.Row:
    """Build the model info section (version, creation time, prediction ID)."""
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
                        html.Span(pred.created_at.strftime("%Y-%m-%d %H:%M") if pred.created_at else "Unknown"),
                        html.Br(),
                        html.Strong("ID: "),
                        html.Code(str(pred.prediction_id))
                    ], className="d-block")
                ], className="py-2")
            ])
        ], width=12)
    ], className="mt-2")


def get_prediction_details(engine, prediction_id, load_performance=False, portfolio_capital=100000, currency="USD", risk_adjustment=0.3):
    """Get detailed information about a prediction

    Args:
        engine: Database engine
        prediction_id: UUID of prediction to show details for
        load_performance: Whether to load live performance data (slow)
        portfolio_capital: Total portfolio capital for position sizing
        currency: Currency symbol (USD/EUR/GBP)
        risk_adjustment: Risk adjustment factor (0-1)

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
                # Live Performance Section
                _build_performance_section(performance, pred, load_performance),

                # Exit Strategy Section (Stop Loss & Take Profit, if available)
                _build_exit_strategy_section(simulation, performance),

                # Simulation Section (if available)
                _build_simulation_section(simulation, portfolio_capital, currency, risk_adjustment),

                # Overview
                _build_overview_row(pred, direction),

                # Direction Probabilities
                _build_direction_probabilities_section(probs),

                # News and Drivers
                dbc.Row([
                    dbc.Col([_build_news_section(db, pred)], width=7),
                    dbc.Col([_build_drivers_section(pred)], width=5)
                ]),

                # Model Info
                _build_model_info_section(pred)
            ], fluid=True)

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
        dbc.ModalBody(id="prediction-modal-body", className="prediction-modal-body-scroll"),
        dbc.ModalFooter(
            dbc.Button("Close", id="close-prediction-modal", className="ms-auto", n_clicks=0)
        )
    ], id="prediction-modal", size="xl", is_open=False, backdrop=True, centered=True)
