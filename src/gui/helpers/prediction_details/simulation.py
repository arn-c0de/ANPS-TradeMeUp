"""Prediction dialog: trading simulation and exit levels."""

import logging

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from src.gui.utils.decision_style import decision_color, risk_color
from src.gui.utils.icons import icon_text
from src.gui.utils.price_format import (
    currency_of_quote,
    currency_prefix,
    followed_change,
    format_price,
    usd_rate,
)
from src.gui.utils.time_format import local_time
from src.models.trading_simulation import TradingSimulation
from src.simulations.risk_calculations import Investment, costs_for_amount, size_investment
from src.utils.json_helpers import ensure_dict as _ensure_dict

logger = logging.getLogger(__name__)


def _load_latest_simulation(db: Session, prediction_id) -> TradingSimulation | None:
    """Load the most recent trading simulation for a prediction, if any."""
    simulation = db.scalar(select(TradingSimulation).where(
        TradingSimulation.prediction_id == prediction_id
    ).order_by(desc(TradingSimulation.created_at)).limit(1))

    logger.info(f"Checking simulation for {prediction_id}")
    logger.info(f"   Found simulation: {simulation is not None}")
    return simulation


def _scale_position(price: float | None, stop: float | None, target: float | None) -> float | None:
    """Place of a price on the way from the stop loss (0) to the take profit (100), in percent.

    It works for both directions: for a falling price the target is below the stop.
    Prices beyond the ends stay at the end. None if a price is missing.
    """
    if not price or not stop or not target or stop == target:
        return None
    return max(0.0, min(100.0, (price - stop) / (target - stop) * 100))


def _price_scale(entry: float | None, current: float | None, stop: float | None,
                 target: float | None, prefix: str = "") -> html.Div | None:
    """Bar from the stop loss to the take profit, split at the entry, with a mark at the current price."""
    start, now = (_scale_position(price, stop, target) for price in (entry, current))
    if start is None:
        return None
    return html.Div([
        html.Span(className="price-scale-loss", style={"width": f"{start:.1f}%"}),
        html.Span(className="price-scale-gain", style={"width": f"{100 - start:.1f}%"}),
        html.Span(className="price-scale-now", style={"left": f"{now:.1f}%"},
                  title=f"Now: {format_price(current, prefix)}") if now is not None else None,
    ], className="price-scale")


def _exit_figure(label: str, price: float | None, hint: str = "", tone: str = "", prefix: str = "") -> html.Div:
    return html.Div([
        html.Small(label, className="text-muted"),
        html.Strong(format_price(price, prefix) if price else "\u2014", className=tone),
        html.Small(hint, className="text-muted") if hint else None,
    ])


def _build_exit_strategy_section(simulation: TradingSimulation | None, performance: dict | None) -> dbc.Row | None:
    """Build the exit strategy (stop loss & take profit) section.

    Returns None when there is no simulation or no stop loss price.
    """
    if not simulation or simulation.stop_loss_price is None:
        return None

    # The levels were placed around the price at the simulation, which can be days after
    # the prediction: with the price at the prediction, a target could be below the entry
    snapshot = _ensure_dict(getattr(simulation, "simulation_metadata", None), {}).get("market_snapshot") or {}
    entry_price = snapshot.get("price") or (performance.get('prediction_price') if performance else None)
    prefix = currency_of_quote(snapshot.get("currency") or (performance or {}).get("currency"))
    current_price = performance.get('current_price') if performance else None
    stop, target = simulation.stop_loss_price, simulation.take_profit_price

    rr_ratio = simulation.risk_reward_ratio or 0
    rr_color = "success" if rr_ratio >= 2.0 else "warning" if rr_ratio >= 1.5 else "danger"
    method = (simulation.stop_loss_type or "unknown").replace("_", " ").capitalize().replace("Atr", "ATR")

    def distance(value, sign=""):
        return f"{sign}{value:.2f}% from entry" if value is not None else ""

    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader(html.Div(icon_text("target", "Exit Strategy"), style={"fontWeight": "bold"}), className="py-1"),
                dbc.CardBody([
                    _price_scale(entry_price, current_price, stop, target, prefix),
                    html.Div([
                        _exit_figure("Stop loss", stop, distance(simulation.stop_loss_pct), "text-danger", prefix),
                        _exit_figure("Entry", entry_price, prefix=prefix),
                        _exit_figure("Now", current_price, prefix=prefix),
                        _exit_figure("Take profit", target, distance(simulation.take_profit_pct, "+"), "text-success", prefix),
                    ], className="exit-figures"),
                    html.Div([
                        html.Span(["Method ", html.Strong(method)]),
                        html.Span(["Risk to reward ", html.Strong(
                            f"1:{rr_ratio:.2f}", className=f"text-{rr_color}") if rr_ratio else html.Strong("unknown")]),
                        html.Span(["Trailing stop ", html.Strong(format_price(simulation.trailing_stop_price, prefix))])
                        if simulation.trailing_stop_price else None,
                    ], className="probability-legend"),
                ], className="py-2")
            ], className="mb-2")
        ], width=12)
    ], className="mb-2")


def _detail(label: str, value, tone: str = "", **width) -> dbc.Col:
    """Label left, value right."""
    return dbc.Col(html.Div([html.Span(label), html.Strong(value, className=tone)], className="kv-row"), **width)


def _cost_cell(label: str, bps: float) -> dbc.Col:
    return _detail(label, f"{bps:.2f} bps", width=12, md=4)


def _risk_cell(label: str, value: float, color: str) -> dbc.Col:
    return dbc.Col([
        html.Div([html.Span(label), html.Strong(f"{value:.2f}")], className="kv-row risk-cell"),
        dbc.Progress(value=value * 100, color=color, style={"height": "4px"}),
    ], width=12, md=4, className="mb-2")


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
    decision_tone = decision_color(decision)

    # None stays None: a missing score is not a risk of zero
    risk_score = simulation.risk_score
    risk_tone = risk_color(risk_score)

    # Extract penny stock info from metadata
    penny_stock_info = (simulation.simulation_metadata or {}).get("penny_stock_info", {})
    is_penny_stock = penny_stock_info.get("is_penny_stock", False)
    is_ultra_penny = penny_stock_info.get("is_ultra_penny_stock", False)
    cost_method = penny_stock_info.get("cost_method", "standard")
    shares_multiplier = penny_stock_info.get("shares_multiplier", 1.0)

    expected_return = simulation.expected_return_pct or 0
    expected_text, expected_color = followed_change(expected_return, simulation.decision)

    # Unknown until the first outcome; not the same as a return of 0%
    actual_text, actual_color = followed_change(simulation.actual_return_pct, simulation.decision)

    risk_breakdown = _ensure_dict(simulation.risk_breakdown, {})
    sim_metadata = _ensure_dict(simulation.simulation_metadata, {})

    # Extract detailed metrics
    position_info = sim_metadata.get("position_info", {})
    cost_details = sim_metadata.get("cost_details", {})
    constraints = sim_metadata.get("constraints", {})
    market_snapshot = sim_metadata.get("market_snapshot", {})

    currency_symbol = currency_prefix(currency)
    investment = size_investment(position_info.get("position_size_pct", 0), risk_score, position_info,
                                 portfolio_capital, risk_adjustment) or Investment(0, 0, 1.0, 0)
    # The stored costs belong to the small position the engine assumes, not to this investment
    cost_bps, cost_breakdown, _ = costs_for_amount(
        simulation.transaction_cost_bps or 0, _ensure_dict(simulation.cost_breakdown, {}),
        market_snapshot.get("price_usd") or market_snapshot.get("price"),
        investment.amount * (usd_rate(currency) or 0))

    return dbc.Row([
        dbc.Col([
            dbc.Card([
                dbc.CardHeader(html.Div(icon_text("flask-conical", "Trading Simulation"), style={"fontWeight": "bold"}), className="py-1"),
                dbc.CardBody([
                    html.Small(
                        f"Simulated {local_time(simulation.created_at):%Y-%m-%d %H:%M}, horizon {simulation.horizon or 'unknown'}"
                        if simulation.created_at else f"Horizon {simulation.horizon or 'unknown'}",
                        className="text-muted d-block mb-2"),

                    # Top Row: Decision, Risk Score, Returns
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(dbc.Badge(decision.upper(), color=decision_tone, className="px-2"),
                                           className="text-center mb-0"),
                                    html.Small("Decision", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color=decision_tone, outline=True)
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(f"{risk_score:.2f}" if risk_score is not None else "—", className=f"text-{risk_tone} text-center mb-0"),
                                    html.Small("Risk Score", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(expected_text, className=f"{expected_color} text-center mb-0"),
                                    html.Small("Expected Return", className="text-center text-muted d-block")
                                ], className="py-1 px-2")
                            ], color="light")
                        ], width=3),
                        dbc.Col([
                            dbc.Card([
                                dbc.CardBody([
                                    html.H5(actual_text, className=f"{actual_color} text-center mb-0"),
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
                                    html.Small(f"Total {cost_bps:.1f} bps", className="text-muted")
                                ], className="py-1"),
                                dbc.CardBody([
                                    dbc.Row([
                                        _cost_cell("Commission, both trades", cost_breakdown.get("commission_bps", 0)),
                                        _cost_cell("Spread", cost_breakdown.get("spread_bps", 0)),
                                        _cost_cell("Slippage", cost_breakdown.get("slippage_bps", 0))
                                    ], className="mb-2"),
                                    dbc.Row([
                                        _cost_cell("Market Impact", cost_breakdown.get("market_impact_bps", 0)),
                                        _cost_cell("Overnight Financing", cost_breakdown.get("overnight_cost_bps", 0)),
                                        _cost_cell("Borrow Cost", cost_breakdown.get("borrow_cost_bps", 0))
                                    ], className="mb-2"),
                                    dbc.Row([
                                        _cost_cell("Regulatory (SEC/FINRA)", cost_breakdown.get("regulatory_bps", 0)),
                                        _detail("Cost ratio at decision", f"{cost_details.get('cost_ratio', 0):.2f}",
                                                "text-warning" if cost_details.get('cost_ratio', 0) > 0.5 else "",
                                                width=12, md=4),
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
                                    html.Small(f"Weighted score {risk_score:.2f}" if risk_score is not None else "Weighted score unknown", className=f"text-{risk_tone}")
                                ], className="py-1"),
                                dbc.CardBody([
                                    dbc.Row([
                                        _risk_cell("Model Uncertainty", risk_breakdown.get("model_uncertainty", 0), "warning"),
                                        _risk_cell("Divergence", risk_breakdown.get("divergence_magnitude", 0), "warning"),
                                        _risk_cell("Volatility Regime", risk_breakdown.get("volatility_regime", 0), "danger")
                                    ], className="mb-2"),
                                    dbc.Row([
                                        _risk_cell("Liquidity Stress", risk_breakdown.get("liquidity_stress", 0), "info"),
                                        _risk_cell("Position Concentration", risk_breakdown.get("position_concentration", 0), "warning"),
                                        _risk_cell("Liquidity Constraint", risk_breakdown.get("liquidity_constraint", 0), "info")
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
                                    html.Strong(icon_text("map-pin", "Simulated Position")),
                                    html.Small(f"Simulated capital {currency_symbol}{portfolio_capital:,.0f}", className="text-muted ms-2")
                                ], className="py-1"),
                                dbc.CardBody([
                                    dbc.Row([
                                        _detail("Position Size", f"{position_info.get('position_size_pct', 0):.1f}%",
                                                "" if constraints.get('position_size_ok', True) else "text-danger", width=12, md=6),
                                        _detail("Position Value", f"{currency_symbol}{portfolio_capital * position_info.get('position_size_pct', 0) / 100:,.0f}",
                                                width=12, md=6),
                                        _detail("Daily Volume", f"${market_snapshot.get('volume_usd', 0):,.0f}",
                                                "" if constraints.get('liquidity_ok', True) else "text-danger", width=12, md=6),
                                        _detail("Constraints", ", ".join(str(name).replace("_", " ") for name in constraints["blocked_by"])
                                                if constraints.get('blocked_by') else "Pass",
                                                "text-warning" if constraints.get('blocked_by') else "text-success", width=12, md=6),
                                    ], className="mb-2"),
                                    # Simulated Investment Row
                                    dbc.Row([
                                        dbc.Col([
                                            # A hold invests nothing, as in the table of simulations
                                            dbc.Alert([
                                                html.H5([
                                                    html.Span("Simulated investment ", className="text-muted"),
                                                    html.Strong("none (hold)" if decision == "hold"
                                                                else f"{currency_symbol}{investment.amount:,.0f}"),
                                                ], className="mb-2"),
                                                html.Small(
                                                    f"{'For a trade: ' if decision == 'hold' else ''}Base ({investment.base_pct:.1f}%): {currency_symbol}{investment.base_amount:,.0f} × Risk Factor ({investment.risk_factor:.3f}) = {currency_symbol}{investment.amount:,.0f}",
                                                    className="text-muted"),
                                            ], color="secondary" if decision == "hold" else "success", className="mb-0")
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
