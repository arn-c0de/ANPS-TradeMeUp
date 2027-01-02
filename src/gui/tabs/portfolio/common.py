"""Portfolio tab: constants and small cells used by several parts."""

import re

import dash_bootstrap_components as dbc
from dash import html

from src.gui.utils.article_list import article_row
from src.gui.utils.company_logos import company_logo
from src.gui.utils.icons import icon_text
from src.services.portfolio_advice import BUY_SCORE, REDUCE_SCORE, SIGNAL_MAX_AGE_DAYS, Signal
from src.services.portfolio_ledger import plain_number
from src.services.portfolio_valuation import Holding

TAB = "portfolio"
DAY_TRADE_PLACE = "trade-day"  # where the buttons are that record a day trade


DEFAULT_BASE = "EUR"


_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}\d")


_KINDS = {"buy": ("Purchase", "primary"), "sell": ("Sale", "warning"),
          "dividend": ("Dividend", "success"), "split": ("Split", "info")}


_KIND_HELP = {
    "buy": "Fill in two of the next three; the third is calculated. Fractions of a share are allowed.",
    "sell": "Fill in two of the next three; the third is calculated. The oldest shares are sold first.",
    "dividend": "Enter the amount before tax, and the tax withheld as fee.",
    "split": "Enter as quantity how many new shares you got for each old one: 4 for a 4:1 split.",
}


_ACTIONS = {
    "buy": ("Buy more", "success"),
    "reduce": ("Reduce", "danger"),
    "overweight": ("Overweight", "warning"),
    "hold": ("Hold", "secondary"),
    "unknown": ("No price", "secondary"),
}


# Days shown in the value chart
_PERIODS = {"1M": 30, "3M": 91, "1Y": 365, "All": None}


# Largest first, except for names; holdings without the figure come last
_SORTINGS = {
    "value": ("Value", lambda h: h.value), "gain": ("Gain", lambda h: h.gain),
    "gain_pct": ("Gain in %", lambda h: h.gain_pct), "day": ("Last session", lambda h: h.day_change),
    "name": ("Name", None),
}


def _percent(value: float | None, signed: bool = True) -> str:
    return "N/A" if value is None else f"{value:+.1f}%" if signed else f"{value:.1f}%"


# Columns left out on small screens, so that value and gain are visible there
_SECONDARY = frozenset({"Broker", "Since", "Quantity", "Price", "Share", "Fee", "Note"})


# Columns whose numbers are compared from row to row
_NUMERIC = frozenset({
    "Quantity", "Price", "Value", "Share", "Gain", "Amount", "Fee", "Total", "Realized gain",
    "Gain from sales", "Dividends after tax",
})


def _table(headers: list[str], rows: list) -> dbc.Table:
    classes = [" ".join(name for name, columns in (("cell-number", _NUMERIC), ("cell-secondary", _SECONDARY))
                        if text in columns) for text in headers]
    for row in rows:
        for cell, extra in zip(row.children, classes, strict=True):
            if extra:
                cell.className = f"{getattr(cell, 'className', None) or ''} {extra}".strip()
    return dbc.Table([
        html.Thead(html.Tr([html.Th(text, className=extra or None)
                            for text, extra in zip(headers, classes, strict=True)])),
        html.Tbody(rows),
    ], hover=True)


def _security(symbol: str, name: str, *aliases: str) -> html.Td:
    """Logo, name and symbol; ``aliases`` are other symbols of the same company."""
    return html.Td(html.Div([
        company_logo(symbol, name, *aliases),
        html.Div([html.Div(name, className="cell-name security-name", title=name),
                  html.Small(symbol, className="text-muted") if name != symbol else None]),
    ], className="security"))


_WHY_ARTICLES = 8


def _why(reasons: list[str], signal: Signal | None, articles: list[dict] | None) -> html.Details:
    """Collapsed explanation of a suggestion: the rules, the signal and the articles behind it."""
    notes = list(reasons)
    found = []
    if signal:
        notes.append(
            f"News signal {signal.score:+.2f} on a scale from -1 (falls) to +1 (rises): {signal.predictions} "
            f"predictions of the last {SIGNAL_MAX_AGE_DAYS} days for {signal.entity_id}, newer and more confident "
            f"ones count more. It is positive from {BUY_SCORE:+.2f} and negative from {REDUCE_SCORE:+.2f}.")
        found = articles or []
        if not found:
            notes.append("The articles behind the predictions are no longer stored.")
        elif len(found) > _WHY_ARTICLES:
            notes.append(f"Below are the latest {_WHY_ARTICLES} of {len(found)} articles behind the predictions.")
        else:
            notes.append("Below are the articles behind the predictions.")
    return html.Details([
        html.Summary("Why"), html.Ul([html.Li(note) for note in notes], className="mb-1 mt-1"),
        *(article_row(article) for article in found[:_WHY_ARTICLES]),
    ], className="small why-details")


def _sum(values) -> float:
    return sum(value for value in values if value is not None)


def _trade_button(action: str, holding: Holding) -> dbc.Button:
    label, icon_name = ("Buy", "plus") if action == "buy" else ("Sell", "wallet")
    return dbc.Button(icon_text(icon_name, label), size="sm", color="secondary", outline=True, id={
        "type": "portfolio-trade", "action": action, "symbol": holding.symbol,
        # Shares are sold from one account; with several the user has to choose
        "broker": holding.brokers[0] if len(holding.brokers) == 1 else "",
    })


def _shares(amount: float, price: float | None) -> str:
    """Number of shares an amount stands for."""
    if not price:
        return ""
    count = amount / price
    number = plain_number(round(count, 2 if count >= 1 else 4))
    return f"{number} share" + ("" if number == "1" else "s")
