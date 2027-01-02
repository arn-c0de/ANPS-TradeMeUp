"""Simulations tab: table of the simulations."""

import logging

import dash_bootstrap_components as dbc
from dash import dcc, html
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, joinedload

from src.gui.utils.company_logos import company_label
from src.gui.utils.date_filter import in_date_range
from src.gui.utils.decision_style import decision_color, risk_color
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.price_format import (
    currency_of_quote,
    currency_prefix,
    format_price,
    percent_change,
)
from src.gui.utils.tables import hide_on_phones, stack_on_phones
from src.gui.utils.time_format import local_time
from src.models.trading_simulation import TradingSimulation
from src.services.market_data import market_data, serve_stale
from src.simulations.risk_calculations import Investment, commission_bps_for, size_investment
from src.utils.json_helpers import ensure_dict as _ensure_dict

logger = logging.getLogger(__name__)

# The table shows the newest; the key figures count all
MAX_ROWS = 200


def _usd_rate(currency: str) -> float | None:
    """Value of one unit of the currency in USD, or None if it is unknown."""
    if currency == "USD":
        return 1.0
    with serve_stale():
        quote = market_data.get_live_price(f"{currency}USD=X")
    return (quote or {}).get("price") or None


_RULE = "\u2500" * 13


def _investment_tooltip(investment: Investment | None, risk_score: float | None, capital: float,
                        risk_adjustment: float, symbol: str) -> str:
    if investment is None:
        return "Portfolio capital not configured"
    risk = "Risk Score: N/A" if risk_score is None else (
        f"Risk Adjustment: {risk_adjustment*100:.0f}% * {risk_score:.2f} = {(risk_score * risk_adjustment)*100:.1f}%")
    return (
        f"Base: {symbol}{investment.base_amount:,.0f} ({investment.base_pct:.1f}% of {symbol}{capital:,.0f})\n"
        f"{risk}\n"
        f"Risk Factor: {investment.risk_factor:.3f}\n"
        f"{_RULE}\n"
        f"Recommended: {symbol}{investment.amount:,.0f}"
    )


def _costs(sim: TradingSimulation, metadata: dict, amount: float | None, usd_rate: float | None,
           symbol: str) -> tuple[float | None, str]:
    """Costs in basis points for the recommended amount, and their breakdown as a tooltip."""
    cost_bps = sim.transaction_cost_bps
    breakdown = _ensure_dict(sim.cost_breakdown, {})
    snapshot = metadata.get("market_snapshot") or {}
    # The stored costs belong to the position the engine assumes, not to this amount
    commission_bps = commission_bps_for(
        breakdown, snapshot.get("price_usd") or snapshot.get("price"), (amount or 0) * (usd_rate or 0))
    if cost_bps is None:
        total = "Total: N/A"
    elif commission_bps is None:
        total = f"Total: {cost_bps:.1f} bps"
    else:
        cost_bps += commission_bps - breakdown["commission_bps"]
        total = (f"Total: {cost_bps:.1f} bps\n= {symbol}{amount * cost_bps / 10_000:,.2f} for "
                 f"{symbol}{amount:,.0f}")
        breakdown = {**breakdown, "commission_bps": commission_bps}
    if not breakdown:
        return cost_bps, total
    parts = {
        "Commission": breakdown.get("commission_bps", 0), "Spread": breakdown.get("spread_bps", 0),
        "Slippage": breakdown.get("slippage_bps", 0), "Market Impact": breakdown.get("market_impact_bps", 0),
        "Overnight": sim.overnight_cost_bps or 0, "Borrow": sim.borrow_cost_bps or 0,
        "Regulatory": breakdown.get("regulatory_bps", 0),
    }
    return cost_bps, "\n".join([*(f"{name}: {bps:.1f} bps" for name, bps in parts.items()), _RULE, total])


def _penny_badge(info: dict) -> dbc.Badge | str:
    method = info.get("cost_method", "standard").replace("_", " ")
    if info.get("is_ultra_penny_stock", False):
        return dbc.Badge(icon("gem"), color="warning", className="ms-1",
                         title=f"Ultra-Penny Stock ({info.get('shares_multiplier', 1.0):.0f}x shares, {method})")
    if info.get("is_penny_stock", False):
        return dbc.Badge(icon("gem"), color="info", className="ms-1", title=f"Penny Stock ({method})")
    return ""


def _stop_loss_tooltip(sim: TradingSimulation, prefix: str) -> str | None:
    if not sim.stop_loss_price:
        return None
    method = f"\nMethod: {sim.stop_loss_type.replace('_', ' ').title()}" if sim.stop_loss_type else ""
    return f"Stop Loss Price: {format_price(sim.stop_loss_price, prefix)}{method}"


def _simulation_row(sim: TradingSimulation, capital: float, risk_adjustment: float,
                    symbol: str, usd_rate: float | None) -> html.Tr:
    entity = sim.entity
    decision = sim.decision or "hold"
    risk_score = sim.risk_score
    expected_text, expected_color = percent_change(sim.expected_return_pct)
    actual_return = sim.actual_return_pct
    actual_text, actual_color = percent_change(actual_return, missing="N/A")
    divergence = sim.divergence_pct
    # Highlight large divergences, but show missing data differently
    if divergence is None:
        divergence_color = "text-muted fst-italic"
    else:
        divergence_color = "text-warning" if abs(divergence) > 2 else "text-muted"
    position_size = sim.position_size_pct
    stop_loss_pct, take_profit_pct = sim.stop_loss_pct, sim.take_profit_pct
    risk_reward_ratio = sim.risk_reward_ratio
    metadata = _ensure_dict(sim.simulation_metadata, {})
    prefix = currency_of_quote((metadata.get("market_snapshot") or {}).get("currency"))

    investment = None
    if position_size is not None and capital > 0:
        investment = size_investment(position_size, risk_score, metadata.get("position_info"), capital, risk_adjustment)
    investment_tooltip = _investment_tooltip(investment, risk_score, capital, risk_adjustment, symbol)
    cost_bps, cost_text = _costs(sim, metadata, investment.amount if investment else None, usd_rate, symbol)

    return html.Tr([
        html.Td(local_time(sim.created_at).strftime("%m-%d %H:%M") if sim.created_at else "N/A",
                title=local_time(sim.created_at).strftime("%Y-%m-%d %H:%M:%S") if sim.created_at else None,
                className="text-muted text-nowrap"),
        html.Td([
            company_label(sim.entity_id, entity.entity_name if entity else None),
            _penny_badge(metadata.get("penny_stock_info", {})),
        ], className="cell-name"),
        html.Td(sim.horizon or "N/A"),
        html.Td(dbc.Badge(decision.upper(), color=decision_color(decision), className="px-2")),
        html.Td(f"{risk_score:.2f}" if risk_score is not None else "—",
                className=f"text-{risk_color(risk_score)} cell-number"),
        html.Td(expected_text, className=f"{expected_color} cell-number"),
        html.Td(
            actual_text,
            className=f"{actual_color} cell-number",
            title="Market data unavailable" if actual_return is None else None
        ),
        html.Td(
            percent_change(divergence, missing="N/A")[0],
            className=f"{divergence_color} cell-number",
            title="Requires actual return data" if divergence is None else None
        ),
        html.Td(f"{cost_bps:.1f}" if cost_bps is not None else "—",
                className="text-muted cell-number",
                title=cost_text),
        html.Td(f"{position_size:.1f}%" if position_size is not None else "—",
                className="cell-number",
                title="Position size as % of portfolio"),
        # Stop Loss column
        html.Td(
            f"-{stop_loss_pct:.2f}%" if stop_loss_pct is not None else "—",
            className="text-danger cell-number",
            title=_stop_loss_tooltip(sim, prefix)
        ),
        # Take Profit column
        html.Td(
            f"+{take_profit_pct:.2f}%" if take_profit_pct is not None else "—",
            className="text-success cell-number",
            title=f"Take Profit Price: {format_price(sim.take_profit_price, prefix)}" if sim.take_profit_price else None
        ),
        # Risk/Reward ratio column
        html.Td(
            f"1:{risk_reward_ratio:.1f}" if risk_reward_ratio is not None else "—",
            className="text-info cell-number" if risk_reward_ratio and risk_reward_ratio >= 2.0 else "text-warning cell-number",
            title=f"Risk/Reward Ratio: {risk_reward_ratio:.2f}" if risk_reward_ratio else None
        ),
        html.Td(
            f"{symbol}{investment.amount:,.0f}"
            if investment is not None and decision != "hold" else "—",
            className="cell-name cell-number",
            title=investment_tooltip if decision != "hold"
            else f"Hold: nothing is invested. For a trade it would be:\n{investment_tooltip}"
        ),
        html.Td([
            html.Div([
                dbc.Button(
                    icon("eye"),
                    id={"type": "sim-detail-btn", "index": str(sim.prediction_id)},
                    color="primary", outline=True,
                    size="sm",
                    className="touch-button",
                    title="View prediction details"
                ),
                dbc.Button(
                    icon("refresh-cw"),
                    id={"type": "refresh-sim", "index": str(sim.simulation_id)},
                    color="info", outline=True,
                    size="sm",
                    title="Refresh simulation"
                ),
                dcc.ConfirmDialogProvider(
                    dbc.Button(icon("trash-2"), color="danger", outline=True, size="sm",
                               title="Delete simulation"),
                    id={"type": "delete-sim", "index": str(sim.simulation_id)},
                    message=f"Delete the {sim.horizon} simulation of "
                            f"{entity.entity_name if entity else sim.entity_id}? This cannot be undone.",
                )
            ], className="table-actions")
        ], className="text-center")
    ])


def _table(rows: list[html.Tr]):
    return stack_on_phones(hide_on_phones(dbc.Table([
        html.Thead(html.Tr([
            html.Th("Timestamp"),
            html.Th("Entity"),
            html.Th("Horizon"),
            html.Th("Decision"),
            html.Th("Risk", className="cell-number", title="Composite risk score (0-1)"),
            html.Th("Expected", className="cell-number", title="Expected return %"),
            html.Th("Actual", className="cell-number", title="Actual return %"),
            html.Th("Diff", className="cell-number", title="Expected - Actual divergence"),
            html.Th("Cost", className="cell-number", title="Total transaction costs in basis points for the amount under Invest (hover for breakdown)"),
            html.Th("Size", className="cell-number", title="Position size as % of portfolio"),
            html.Th("Stop Loss", className="cell-number", title="Stop loss distance from entry (hover for price)"),
            html.Th("Take Profit", className="cell-number", title="Take profit target (hover for price)"),
            html.Th("R:R", className="cell-number", title="Risk/Reward ratio"),
            html.Th("Invest", className="cell-number", title="Recommended investment size (risk-adjusted)"),
            html.Th("Actions", className="text-center")
        ])),
        html.Tbody(rows)
    ], hover=True), "Timestamp", "Risk", "Diff", "Cost", "Size", "Stop Loss", "Take Profit", "R:R"), "Entity", "Actions")


def filter_simulations(stmt, entity_filter=None, date_range=None, decision_filter="all", horizon_filter="all"):
    """Limit a statement on simulations to the filters of the tab."""
    if entity_filter:
        stmt = stmt.where(TradingSimulation.entity_id.in_(entity_filter))
    if decision_filter and decision_filter != "all":
        stmt = stmt.where(TradingSimulation.decision == decision_filter)
    if horizon_filter and horizon_filter != "all":
        stmt = stmt.where(TradingSimulation.horizon == horizon_filter)
    return in_date_range(stmt, TradingSimulation.created_at, date_range)


def get_simulation_table(engine, entity_filter=None, date_range=None, decision_filter="all", horizon_filter="all", portfolio_capital=100000, risk_adjustment=0.3, currency="USD"):
    """Get simulations table with filters and portfolio context."""
    try:
        with Session(engine, expire_on_commit=False) as db:
            stmt = select(TradingSimulation).options(
                joinedload(TradingSimulation.entity)
            ).order_by(desc(TradingSimulation.created_at))
            stmt = filter_simulations(stmt, entity_filter, date_range, decision_filter, horizon_filter)

            simulations = db.scalars(stmt.limit(MAX_ROWS)).all()
            if not simulations:
                if db.scalar(select(TradingSimulation.simulation_id).limit(1)) is None:
                    return dbc.Alert("No simulations yet. They are made from predictions.", color="info")
                return dbc.Alert("No simulations match the current filters.", color="info")

            symbol, usd_rate = currency_prefix(currency), _usd_rate(currency)
            return _table([_simulation_row(sim, portfolio_capital, risk_adjustment, symbol, usd_rate)
                           for sim in simulations])
    except Exception as e:
        logger.error("Error loading simulations: %s", e, exc_info=True)
        return dbc.Alert(
            icon_text("triangle-alert", "Unable to load simulations. Details are in the server log."),
            color="warning"
        )
