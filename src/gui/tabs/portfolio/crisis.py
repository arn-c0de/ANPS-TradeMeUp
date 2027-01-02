"""Portfolio tab: the emergency mode."""

import dash_bootstrap_components as dbc
from dash import html

from src.gui.tabs.dashboard_crisis import situation_view
from src.gui.utils.price_format import format_money
from src.gui.utils.time_format import local_time
from src.models.database import get_scoped_session, utc_now
from src.services.market_crisis import SHOCK_FALL, SHOCK_VIX, load_situation
from src.services.portfolio_advice import (
    HIT_RATE_DAYS,
    Limits,
    OrderRules,
    Plan,
    load_evidence,
    make_plan,
)
from src.services.portfolio_crisis import (
    PAST_AVERAGE,
    PAST_BAD,
    PAST_HIGHER,
    PAST_SHOCKS,
    SEVERE_FALL,
    CrisisPlan,
    crisis_plan,
    is_active,
)

from .advice import _order, _record_button
from .common import _security, _table, _why


def emergency_active(mode: str | None) -> bool:
    """Whether the mode applies now; looks at the situation only if that matters."""
    return is_active(mode, None if mode in ("on", "off") else load_situation())


def _past_note() -> dbc.Alert:
    return dbc.Alert([
        html.Strong("Selling everything in a shock was usually a mistake. "),
        f"After {PAST_SHOCKS} shocks since 1990 (VIX at least {SHOCK_VIX:g} and {SHOCK_FALL:g}% in a week) the "
        f"S&P 500 was higher 20 sessions later in {PAST_HIGHER:.0%} of the cases, by {PAST_AVERAGE:+.1f}% on average. "
        f"In one of ten cases it lost more than {-PAST_BAD:.1f}%. So only sales with a reason of their own are "
        "listed. This is a rule of thumb, not investment advice.",
    ], color="info", className="small")


def _sales_view(result: CrisisPlan, base: str, plan: Plan, evidence: dict) -> list:
    if not result.value:
        return [html.P("There are no holdings with a price.", className="text-muted small mb-0")]
    parts = [html.P(
        f"If your holdings fell like the market in spring 2020 ({SEVERE_FALL:.0%}), you would lose about "
        f"{format_money(result.severe_loss, base)} of {format_money(result.value, base)}. If you could not bear "
        "that, you hold too much in shares, whatever the news say.", className="small")]
    if result.sales:
        parts.append(html.Div(_table(["Security", "Sell", "Reason", ""], [
            html.Tr([
                _security(sale.holding.symbol, sale.holding.name, sale.holding.prediction_ticker),
                html.Td(_order(sale.amount, sale.holding.value / sale.holding.quantity, None, base),
                        className="text-nowrap"),
                html.Td([", ".join(sale.reasons), _why(
                    list(sale.details), sale.signal, evidence.get(sale.holding.prediction_ticker))]),
                html.Td(_record_button("sell", sale.holding.symbol, sale.amount,
                                       sale.holding.value / sale.holding.quantity, base, sale.holding.brokers)),
            ]) for sale in result.sales
        ]), className="table-responsive why-table"))
        parts.append(html.P("Keep the rest. Nothing is sold automatically.", className="small text-muted mb-0"))
    else:
        parts.append(html.P([html.Strong("Sell nothing. "), "No holding is above your limit" + ("" if plan.unproven else " or has bad news of its own")
                             + ", and your cash covers the money you need."], className="mb-0"))
    if result.missing:
        parts.append(dbc.Alert(f"Even if you sold everything, {format_money(result.missing, base)} of the money "
                               "you need would be missing.", color="danger", className="mt-2 mb-0"))
    if plan.unproven and not plan.failing:
        parts.append(html.P(f"Bad news about single companies are left out here: {plan.doubt}.",
                            className="small text-muted mt-2 mb-0"))
    elif plan.failing:
        parts.append(html.P(f"Only {plan.hit_rate:.0%} of {plan.hit_count:,} predictions of a rise or fall that ended in the last "
                            f"{HIT_RATE_DAYS} days had the right direction. That is no better than {plan.yardstick}, so "
                            "bad news about single companies are left out here.", className="small text-muted mt-2 mb-0"))
    return parts


def emergency_view(base: str, mode: str | None, needed: float | None, limits: Limits, rules: OrderRules) -> html.Div:
    """The situation and, while the mode is active, what to sell."""
    situation = load_situation()
    parts = situation_view(situation)
    if not is_active(mode, situation):
        hint = ("The emergency mode is off, even if the situation gets worse." if mode == "off" else
                "The emergency mode is not active. It turns on at the level Emergency; choose On to see its "
                "suggestions now.")
        return html.Div([*parts, html.P(hint, className="small text-muted mt-2 mb-0")])
    plan = make_plan(base, None, limits, rules, True, local_time(utc_now()).date())
    result = crisis_plan(plan, needed)
    evidence = {}
    if signals := [sale.signal for sale in result.sales if sale.signal]:
        with get_scoped_session() as db:
            evidence = load_evidence(db, signals)
    return html.Div([*parts, html.Hr(), _past_note(), *_sales_view(result, base, plan, evidence)])
