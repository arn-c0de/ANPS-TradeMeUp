"""Portfolio tab: contents of the dialogs for pasted lists and dates."""

from datetime import date

import dash_bootstrap_components as dbc
from dash import dcc, html
from sqlalchemy import select

from src.gui.utils.price_format import format_money
from src.models.database import get_scoped_session
from src.models.entities import Entity
from src.models.portfolio import PortfolioAsset
from src.services.market_data import market_data
from src.services.portfolio_csv import trade_numbers
from src.services.portfolio_ledger import (
    PortfolioInputError,
    complete_amounts,
    normalize_symbol,
    plain_number,
)
from src.services.portfolio_paste import from_gain_and_value, same_name
from src.services.portfolio_valuation import CurrencyConverter, quote_price, unusual_price

from .common import _ISIN, _KINDS, _security, _table


def _dates_rows(trades: list, assets: dict) -> html.Table | html.Div:
    """One date field per trade, newest first."""
    if not trades:
        return html.Div("No trades.", className="text-muted")
    today = date.today().isoformat()
    return html.Table([
        html.Thead(html.Tr([html.Th("Date"), html.Th("Type"), html.Th("Security"), html.Th("Broker"),
                            html.Th("Quantity", className="text-end"), html.Th("Price", className="text-end")])),
        html.Tbody([html.Tr([
            html.Td(dcc.Input(id={"type": "portfolio-trade-date", "index": str(t.transaction_id)}, type="date",
                              value=t.traded_on.isoformat(), max=today, className="form-control form-control-sm")),
            html.Td(dbc.Badge(_KINDS[t.kind][0], color=_KINDS[t.kind][1])),
            _security(t.symbol, assets[t.symbol].name, assets[t.symbol].prediction_ticker),
            html.Td(t.broker),
            html.Td("" if t.kind == "dividend" else plain_number(t.quantity), className="text-end"),
            html.Td(format_money(float(t.price), t.currency) if t.kind != "split" else "", className="text-end"),
        ]) for t in sorted(trades, key=lambda t: (t.traded_on, t.created_at), reverse=True)]),
    ], className="table table-sm align-middle mb-0")


def _trade_total(kind: str, quantity, price, amount, currency: str) -> html.Span | None:
    """What the numbers of the trade dialog mean, before they are saved."""
    if kind not in ("buy", "sell") or sum(value not in (None, "") for value in (quantity, price, amount)) < 2:
        return None
    try:
        quantity, price = complete_amounts(**trade_numbers(quantity=quantity, price=price, amount=amount))
    except PortfolioInputError as error:
        return html.Span(str(error), className="text-warning")
    return html.Span(f"{plain_number(quantity)} × {plain_number(price)} {currency} = "
                     f"{format_money(float(quantity * price), currency)}", className="text-muted")


def _find_symbol(text: str | None) -> tuple[str, dict | None]:
    """Symbol and quote for what the user typed, a symbol or an ISIN."""
    text = (text or "").strip().upper()
    if _ISIN.fullmatch(text):
        found = market_data.find_symbol(text)
        if not found:
            raise PortfolioInputError("No security found for this ISIN. Enter its Yahoo symbol instead.")
        text = found
    symbol = normalize_symbol(text)
    return symbol, market_data.get_live_price(symbol)


def _paste_preview(positions: list, form: str, currency: str, traded_on: date) -> html.Div:
    """Editable table of the positions found, with what looks wrong about them."""
    with get_scoped_session() as db:
        known = list(db.execute(select(PortfolioAsset.symbol, PortfolioAsset.name).order_by(PortfolioAsset.symbol)))
        companies = list(db.execute(
            select(Entity.entity_id, Entity.entity_name).where(Entity.entity_type == "company").order_by(Entity.entity_id)
        ))
    fx, rows = CurrencyConverter(currency), []
    for index, position in enumerate(positions):
        symbol = same_name(position.name, known) or same_name(position.name, companies)
        identifier = position.name.strip().upper()
        if not symbol and _ISIN.fullmatch(identifier):
            symbol = market_data.find_symbol(identifier)
        quote = market_data.get_live_price(symbol) if symbol else None
        priced = quote_price(quote)
        rate = fx.rate(priced[1]) if priced else None
        now = priced[0] * rate if rate else None
        quantity, price, hint = position.first, position.second, None
        if form == "gain":
            quantity = price = None
            if now:
                quantity, price = from_gain_and_value(position.first, position.second, now)
            hint = "Estimated from today's price" if now else None
        if not symbol:
            hint = "Not found: enter the symbol"
        elif not now:
            hint = "No price: check the symbol"
        elif form == "quantity" and price:
            hint = unusual_price(quote, symbol, float(price), currency, traded_on)
        if position.unclear:
            hint = " ".join(filter(None, [hint, "Unclear separator in your list: check quantity and price"]))

        def cell(field: str, value, index=index, **props) -> html.Td:
            return html.Td(dcc.Input(
                id={"type": f"portfolio-paste-{field}", "index": index}, value=value,
                className="form-control form-control-sm w-100", **props))

        rows.append(html.Tr([
            html.Td(position.name), cell("symbol", symbol or "", style={"minWidth": "8rem"}),
            html.Td(quote["name"] if quote else "", className="text-muted"),
            cell("quantity", None if quantity is None else plain_number(quantity).replace(",", "")),
            cell("price", None if price is None else plain_number(price).replace(",", "")),
            html.Td(format_money(now, currency)), html.Td(hint, className="text-warning small"),
        ]))
    return _table(["Your list", "Symbol", "Found", "Quantity", "Purchase price", "Price today", "Please check"], rows)
