"""Portfolio tab: how much to invest while prices are low."""

from dash import html

from src.gui.tabs.market_entry import entry_chart, entry_view, markets_table
from src.gui.utils.price_format import format_money
from src.models.database import utc_now
from src.services.market_crisis import STOCKS
from src.services.market_entry import (
    MARKETS,
    Entry,
    amount_due,
    load_closes,
    load_entries,
    load_entry,
)
from src.services.portfolio_advice import OrderRules, available_cash
from src.services.portfolio_valuation import Portfolio, load_portfolio


def _bought_since(portfolio: Portfolio, entry: Entry) -> float:
    """Purchases less sales since the first step, in the base currency."""
    return sum(
        (1 if trade.kind == "buy" else -1) * float(trade.quantity * trade.price)
        * (portfolio.fx.rate(trade.currency, trade.traded_on) or 0.0)
        for trade in portfolio.transactions
        if trade.kind in ("buy", "sell") and trade.traded_on >= entry.started)


def _money(portfolio: Portfolio, budget: float | None, needed: float | None) -> float:
    """What can be invested. Money needed soon is not."""
    return max(available_cash(portfolio) - max(needed or 0.0, 0.0), 0.0) if budget is None else max(budget, 0.0)


def steps_due(symbol: str, portfolio: Portfolio, budget: float | None, needed: float | None) -> float:
    """What the steps of a market reached so far leave to invest now."""
    entry = load_entry(utc_now().date(), symbol)
    if entry is None or not entry.cheap:
        return 0.0
    return amount_due(entry, _money(portfolio, budget, needed), _bought_since(portfolio, entry))


def _amount_text(entry: Entry, market: str, money: float, bought: float, rules: OrderRules, base: str) -> list:
    if money <= 0:
        return ["Enter your cash balance or the money to invest below to get an amount."]
    due = amount_due(entry, money, bought)
    basis = f"You have {format_money(money, base)} to invest"
    basis += (f" and bought for {format_money(bought, base)} more than you sold since {entry.started}. "
              if bought > 0 else ". ")
    if due < rules.smallest:
        return [html.Strong("Buy nothing now. "), basis,
                "That covers the steps reached so far." if due <= 0 else
                f"Only {format_money(due, base)} is due, less than the smallest sensible order of "
                f"{format_money(rules.smallest, base)}."]
    return [html.Strong(f"Invest {format_money(due, base)} in a fund on the {market}. "), basis,
            f"Keep {format_money(money - due, base)} for the next steps."
            if entry.next_step else "All steps are reached."]


def entry_plan(symbol: str | None, base: str, budget: float | None, needed: float | None, rules: OrderRules) -> html.Div:
    """The steps and the amount that is due."""
    symbol = symbol if symbol in MARKETS else STOCKS
    entries = load_entries(utc_now().date())
    entry, closes = entries[symbol], load_closes(symbol)
    parts = entry_view(entry, symbol)
    if entry and closes is not None:
        parts.insert(1, entry_chart(entry, closes, symbol))
    if entry is None or not entry.cheap:
        return html.Div([*parts, markets_table(entries)])
    portfolio = load_portfolio(base)
    money = _money(portfolio, budget, needed)
    return html.Div([
        html.P(_amount_text(entry, MARKETS[symbol].name, money, _bought_since(portfolio, entry), rules, base), className="mb-2"),
        *parts,
        html.P("Trades recorded after you entered your cash balance are taken off it. The emergency mode "
               "pauses purchases because of news, not these steps. This is a rule of thumb, not investment advice.",
               className="small text-muted mt-2 mb-0"),
        markets_table(entries),
    ])
