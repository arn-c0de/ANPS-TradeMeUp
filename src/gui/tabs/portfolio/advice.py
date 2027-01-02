"""Portfolio tab: suggestions and what they are based on."""

from datetime import date, datetime

import dash_bootstrap_components as dbc
from dash import html

from src.gui.utils.icons import direction_icon, icon_text
from src.gui.utils.price_format import format_money
from src.gui.utils.time_format import local_time
from src.models.database import get_scoped_session, utc_now
from src.services.market_crisis import load_situation
from src.services.market_data import serve_stale
from src.services.market_entry import load_entries
from src.services.portfolio_advice import (
    ACTIVITY_DAYS,
    BUY_SCORE,
    HIT_RATE_DAYS,
    MIN_SCORED,
    MIN_WEEKLY_SECURITIES,
    REDUCE_SCORE,
    REDUCE_SHARE,
    SECTOR_FUNDS,
    Candidate,
    Limits,
    OrderRules,
    Plan,
    effective_positions,
    judged_from,
    load_activity,
    load_evidence,
    load_headlines,
    make_plan,
    may_be_luck,
    sector_values,
    signals_fail,
    waiting_time,
    yardstick,
)
from src.services.portfolio_ledger import plain_number
from src.services.portfolio_valuation import (
    Holding,
    load_portfolio,
    unrecorded_splits,
    value_history,
)
from src.utils.urls import public_web_link

from .common import _ACTIONS, DEFAULT_BASE, TAB, _security, _shares, _table, _why


def _form_number(value: float) -> str:
    """A number for the trade form, which takes no thousands separators."""
    return plain_number(value).replace(",", "")


def _record_button(action: str, symbol: str, amount: float, price: float | None, base: str,
                   brokers: tuple[str, ...] = (), place: str = TAB) -> dbc.Button | None:
    """Opens the trade form with a suggestion filled in. ``place`` keeps the ids of two tabs apart."""
    if not price:
        return None
    return dbc.Button(
        icon_text("plus", "Record"), size="sm", color="secondary", outline=True,
        title="Opens the trade form with these numbers. Nothing is ordered at your broker.",
        id={"type": "portfolio-order", "place": place, "action": action, "symbol": symbol,
            # As precise as trades are stored: a rounded quantity can exceed what is held
            "quantity": _form_number(amount / price), "price": _form_number(round(price, 4) if price >= 1 else price),
            "currency": base, "broker": brokers[0] if len(brokers) == 1 else ""})


def _signal_cell(signal, symbol: str) -> html.Td:
    if signal is None:
        return html.Td("No recent news", className="text-muted text-nowrap")
    direction = "up" if signal.score >= BUY_SCORE else "down" if signal.score <= REDUCE_SCORE else "flat"
    return html.Td([direction_icon(direction), f" {signal.expected_return_pct:+.1f}%", html.Br(),
                    html.Small(f"{signal.predictions} predictions" + (
                        f" for {signal.entity_id}" if signal.entity_id != symbol else ""), className="text-muted")], className="text-nowrap")


def _headline_cell(headline, why: html.Details) -> html.Td:
    if not headline:
        return html.Td(why, className="cell-fill")
    title, url = headline
    link = html.A(title, href=url, target="_blank", rel="noopener noreferrer", className="news-title") \
        if (url := public_web_link(url)) else title
    return html.Td([html.Span(link, title=title), why], className="cell-fill")


def _advice_reasons(item, plan: Plan) -> list[str]:
    """The rule behind the suggestion for a holding, with its figures."""
    limits, holding, signal = plan.limits, item.holding, item.signal
    if item.action == "unknown":
        return ["There is no current price, so neither its value nor its share is known. Your limits "
                "count it with what it cost."]
    share = holding.value / plan.capital
    limit = (f"It makes up {share:.1%} of your holdings and money. " + (
        "Funds have no limit." if holding.is_fund else f"Your limit for one stock is {limits.position:.0%}."))
    if item.action == "reduce":
        return [f"The news signal is negative. Then {REDUCE_SHARE:.0%} of the holding is sold, or what is above "
                "your limit if that is more. A sale is at least as large as the smallest order that is worth "
                "its fees.", limit]
    if item.action == "overweight":
        return ["It is above your limit, and what is above it is sold. The news are not the reason.", limit]
    if item.action == "buy":
        return ["The news signal is positive, and your money and limits allow a purchase. Strong signals, calm "
                "prices and sectors with little weight get more.", limit]
    if signal is None:
        return ["There are no recent predictions for it, and it is not far enough above your limit for a sale that "
                "is worth its fees." if not holding.is_fund and share > limits.position else
                "There are no recent predictions for it, and it is within your limits.", limit]
    if signal.score <= REDUCE_SCORE:
        if not plan.unproven:
            return ["The news signal is negative, but the holding is worth no more than the fee of a sale.", limit]
        return [f"The news signal is negative, but {plan.doubt}. That is no reason to sell.", limit]
    if signal.score < BUY_SCORE:
        return ["The news signal is neither positive nor negative enough to act.", limit]
    return ["The news signal is positive, but there is no purchase: " + plan.obstacle(Candidate(
        holding.symbol, holding.sector, holding.is_fund, signal, holding.value,
        holding.value / holding.quantity)) + ".", limit]


def _order(amount: float, price: float | None, sigma_pct: float | None, base: str) -> list:
    """Amount of an order, its shares, and what it usually moves in a month."""
    lines = [html.Div(format_money(amount, base), className="cell-name")]
    if price:
        lines.append(html.Small(f"{_shares(amount, price)} at {format_money(price, base)}",
                                className="text-muted d-block"))
    if sigma_pct:
        lines.append(html.Small(f"usually \u00b1{format_money(amount * sigma_pct / 100, base)} a month",
                                className="text-muted d-block"))
    return lines


def _advice_row(item, headlines: dict, evidence: dict, plan: Plan, base: str) -> html.Tr:
    label, color = _ACTIONS[item.action]
    holding, amount, button = item.holding, "", None
    if item.action in ("buy", "reduce", "overweight"):
        sigma = item.signal.sigma_pct if item.action == "buy" else None
        price = holding.value / holding.quantity
        amount = _order(item.amount, price, sigma, base)
        button = _record_button("buy" if item.action == "buy" else "sell", holding.symbol, item.amount,
                                price, base, holding.brokers)
    if item.action == "overweight":
        amount.append(html.Small(f"above your {plan.limits.position:.0%} limit", className="text-muted"))
    return html.Tr([
        _security(holding.symbol, holding.name, holding.prediction_ticker),
        html.Td(dbc.Badge(label, color=color, className="decision")),
        html.Td(amount, className="text-nowrap"),
        html.Td(f"{item.weight:.1%}"),
        _signal_cell(item.signal, holding.symbol),
        _headline_cell(headlines.get(holding.prediction_ticker), _why(
            _advice_reasons(item, plan), item.signal, evidence.get(holding.prediction_ticker))),
        html.Td(button),
    ])


def _hit_rate_note(count: int, rate: float | None, always_up: float | None = None, judged: date | None = None) -> dbc.Alert:
    period = f"in the last {HIT_RATE_DAYS} days"
    if count < MIN_SCORED:
        return dbc.Alert(
            f"Only {count} predictions of a rise or fall ended {period}. It takes {MIN_SCORED} to tell whether these "
            f"signals work. {waiting_time(judged)} Until then no amounts for purchases are shown, and bad news are no reason to sell.", color="warning")
    text = f"{rate:.0%} of {count:,} predictions of a rise or fall that ended {period} had the right direction."
    if signals_fail(count, rate, always_up):
        return dbc.Alert(f"{text} That is no better than {yardstick(always_up)}, so no amounts for purchases are shown, "
                         "and bad news are no reason to sell.", color="danger")
    if may_be_luck(count, rate, always_up):
        return dbc.Alert(f"{text} That is better than {yardstick(always_up)}, but by so little that it can be luck. "
                         "Treat the amounts as a starting point for your own research.", color="warning")
    return dbc.Alert(f"{text} The suggestions are rules of thumb, not investment advice.", color="info")


def _activity_note(securities: int, latest: datetime | None) -> dbc.Alert | html.P:
    """Whether enough new predictions arrive to judge the signals some day."""
    last = f"the latest is from {local_time(latest):%Y-%m-%d %H:%M}" if latest else "there are none yet"
    if securities >= MIN_WEEKLY_SECURITIES:
        return html.P(f"New predictions for {securities} securities in the last {ACTIVITY_DAYS} days; {last}.",
                      className="small text-muted")
    return dbc.Alert(
        f"New predictions for only {securities} securities in the last {ACTIVITY_DAYS} days; {last}. It takes "
        f"{MIN_WEEKLY_SECURITIES} a week to find out whether the signals work. Check with ./run.sh status "
        "that the worker is running: it does not start again after a restart of the computer.",
        color="warning")


def _diversification(holdings: list[Holding], ideas: list, limits: Limits, capital: float) -> html.Div:
    sectors = sector_values(holdings)
    total = sum(sectors.values())
    if not total:
        return html.Div()
    notes = [f"Your {len([h for h in holdings if h.value])} securities are as spread out as "
             f"{effective_positions(holdings):.1f} equally large ones (a fund counts as one)."]
    notes += [
        f"{name} makes up {value / total:.0%}, more than your limit of {limits.sector:.0%}."
        for name, value in sectors.items()
        if name not in ("Funds", "Unknown") and value > limits.sector * capital
    ]
    if funds := sectors.get("Funds"):
        notes.append(f"Funds make up {funds / total:.0%}. Their own sectors are not visible here, "
                     "so a broad fund may already cover the sectors below.")
    by_sector = {}
    for idea in ideas:
        by_sector.setdefault(idea.sector, []).append(idea.symbol)
    missing = [name for name in SECTOR_FUNDS if name not in sectors]
    return html.Div([
        html.H6("Diversification", className="mt-3"),
        html.Ul([html.Li(note) for note in notes], className="small mb-2"),
        html.Div([
            html.Div(_table(["Sector you do not hold", "Example fund", "Positive news signal"], [
                html.Tr([html.Td(name), html.Td(SECTOR_FUNDS[name]),
                         html.Td(", ".join(by_sector.get(name, [])) or "None", className="text-muted")])
                for name in missing
            ]), className="table-responsive"),
            html.Small("The example funds are listed in the US. Brokers in the EU usually offer a UCITS "
                       "fund for the same sector instead.", className="text-muted"),
        ]) if missing else None,
    ])


def preload_prices() -> None:
    """Load what the tab needs from Yahoo, so that it opens without waiting."""
    with serve_stale():
        load_entries(utc_now().date())
        portfolio = load_portfolio(DEFAULT_BASE)
        if portfolio.holdings:
            value_history(portfolio)
            unrecorded_splits(portfolio)
            load_situation()
            _advice(DEFAULT_BASE, None, Limits(), OrderRules())


def _for_entity(plan: Plan, entity_id: str, base: str) -> list:
    """What a prediction's security means for the portfolio, as parts of a sentence."""
    signal = plan.signals.get(entity_id)
    item = next((a for a in plan.advice if entity_id in (a.holding.prediction_ticker, a.holding.symbol)), None)
    if item:
        holding = item.holding
        parts = [f"You hold {plain_number(round(holding.quantity, 4))} {holding.symbol}"]
        if item.action == "unknown":
            return [*parts, ", but there is no price for it."]
        parts.append(f" worth {format_money(holding.value, base)}, {item.weight:.1%} of your holdings. ")
        label = {"buy": "Buy more: ", "reduce": "Reduce by ", "overweight": "Above your limit by "}.get(item.action)
        if label:
            return [*parts, html.Strong([label, format_money(item.amount, base)]),
                    f", {_shares(item.amount, holding.value / holding.quantity)}."]
        if signal and signal.score >= BUY_SCORE and not plan.unproven:
            if holding.symbol in plan.bought:
                return [*parts, html.Strong("Hold."), " You bought it today."]
            if plan.paused:
                return [*parts, html.Strong("Hold."), " Purchases are paused by the emergency mode."]
            return [*parts, html.Strong("Hold."), " The signal is positive, but your money or limits allow no purchase."]
        return [*parts, html.Strong("Hold.")]
    idea = next((i for i in plan.ideas if i.symbol == entity_id), None)
    if idea and entity_id in plan.orders:
        amount = plan.orders[entity_id]
        shares = _shares(amount, idea.price)
        return ["You do not hold it. ", html.Strong(["Buy for ", format_money(amount, base)]),
                f", {shares}." if shares else ".",
                f" It usually moves by \u00b1{format_money(amount * signal.sigma_pct / 100, base)} a month."]
    if signal is None:
        reason = "there is no recent 5- or 20-day prediction for it."
    elif signal.score < BUY_SCORE:
        reason = "its recent predictions taken together are not positive enough."
    elif idea is None:
        reason = "it has too few predictions, is very small, or others have stronger signals."
    else:
        reason = f"{plan.obstacle(idea)}."
    return ["You do not hold it. ", html.Strong("No purchase: "), reason]


def _advice(base: str, budget: float | None, limits: Limits, rules: OrderRules, paused: bool = False,
            reserve: float | None = None):
    plan = make_plan(base, budget, limits, rules, paused, local_time(utc_now()).date(), reserve)
    holdings, ideas, advice, orders = plan.holdings, plan.ideas, plan.advice, plan.orders
    budget, cash, spent = plan.budget, plan.cash, plan.spent
    hit_count, hit_rate = plan.hit_count, plan.hit_rate
    shown = [item.signal for item in advice if item.signal] + [idea.signal for idea in ideas]
    with get_scoped_session() as db:
        headlines = load_headlines(db, shown)
        evidence = load_evidence(db, shown)
        activity = load_activity(db)
        judged = judged_from(db, hit_count) if hit_count < MIN_SCORED else None

    if plan.unproven:
        money = ""
    elif plan.paused:
        money = "Purchases are paused by the emergency mode above."
    elif budget <= 0:
        money = "Enter the money you want to invest, or your cash balance below, to get amounts for purchases."
    else:
        money = f"{format_money(spent, base)} of {format_money(budget, base)} is allocated."
        if plan.fees:
            money = f"{money[:-1]}, and {format_money(plan.fees, base)} pays the fees."
        if budget - spent - plan.fees >= 0.01:
            money += (f" {format_money(budget - spent - plan.fees, base)} stays as cash, because no further "
                      "purchase fits your limits, the signals and the smallest order of "
                      f"{format_money(rules.smallest, base)}.")
    if (reserve or 0) > 0 and not plan.unproven and not plan.paused and budget < cash:
        money += f" {format_money(min(reserve, cash), base)} is kept back, as you need it within a year."
    if 0 < cash < budget:
        money += f" That is more than the {format_money(cash, base)} you have in cash."
    return html.Div([
        _hit_rate_note(hit_count, hit_rate, plan.always_up, judged),
        _activity_note(*activity),
        html.P(f"{money} This section always covers all brokers, whatever the filter above says.",
               className="small text-muted"),
        html.Div([
            html.H6("Your holdings"),
            html.Div(_table(
                ["Security", "Suggestion", "Amount", "Share", "News signal", "Latest article", ""],
                [_advice_row(item, headlines, evidence, plan, base) for item in advice],
            ), className="table-responsive why-table"),
        ]) if advice else None,
        html.H6("New positions", className="mt-3"),
        html.Div(_table(
            ["Security", "Sector", "Amount", "News signal", "Latest article", ""],
            [html.Tr([
                _security(idea.symbol, idea.signal.name),
                html.Td(idea.sector),
                html.Td(_order(orders[idea.symbol], idea.price, idea.signal.sigma_pct, base)
                        if idea.symbol in orders else [
                            html.Div("Watch"), html.Small(f"because {plan.obstacle(idea)}")],
                        className="text-nowrap" if idea.symbol in orders else "text-muted"),
                _signal_cell(idea.signal, idea.symbol),
                _headline_cell(headlines.get(idea.symbol), _why([
                    "You do not hold it, and its news signal is among the strongest compared with how much its "
                    "price usually moves."], idea.signal, evidence.get(idea.symbol))),
                html.Td(_record_button("buy", idea.symbol, orders[idea.symbol], idea.price, base)
                        if idea.symbol in orders else None),
            ]) for idea in ideas],
        ), className="table-responsive why-table") if ideas else html.Div(
            "No security outside your portfolio has a positive signal at the moment.",
            className="text-muted small"),
        _diversification(holdings, ideas, limits, plan.capital),
    ])


def _limit(percent, default: float) -> float:
    return min(max(percent or default, 0.1), 100) / 100


def _settings(position, sector, risk, fee, whole_shares) -> tuple[Limits, OrderRules]:
    """Limits and rules from the inputs above the suggestions."""
    return (Limits(_limit(position, 10), _limit(sector, 30), _limit(risk, 1)),
            OrderRules(max(fee or 0, 0), bool(whole_shares)))
