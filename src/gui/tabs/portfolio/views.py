"""Portfolio tab: metrics, tables and figures of the holdings."""

from datetime import timedelta

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import html

from src.gui.components import metric_card
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.plot_theme import ACCENT, apply_dark_theme, message_figure
from src.gui.utils.price_format import format_money, gain_class
from src.gui.utils.tables import stack_on_phones
from src.services.portfolio_advice import effective_positions, sector_values
from src.services.portfolio_ledger import plain_number
from src.services.portfolio_valuation import Holding, combine_brokers, sector_of

from .common import (
    _KINDS,
    _PERIODS,
    _SORTINGS,
    _percent,
    _security,
    _sum,
    _table,
    _trade_button,
)


def _filter(holdings: list[Holding], brokers, sectors, text) -> list[Holding]:
    text = (text or "").strip().lower()
    return [
        h for h in holdings
        if (not brokers or h.brokers[0] in brokers)
        and (not sectors or h.sector in sectors)
        and (text in h.symbol.lower() or text in h.name.lower())
    ]


def _sorted(holdings: list[Holding], by: str | None) -> list[Holding]:
    figure = _SORTINGS.get(by, _SORTINGS["value"])[1]
    if figure is None:
        return sorted(holdings, key=lambda h: h.name.lower())
    return sorted(holdings, key=lambda h: (figure(h) is None, -(figure(h) or 0)))


def _trade_matches(portfolio, item, brokers, sectors, text) -> bool:
    """The filter of the holdings, for a trade or sale of any security ever held."""
    asset, text = portfolio.assets[item.symbol], (text or "").strip().lower()
    return ((not brokers or item.broker in brokers)
            and (not sectors or sector_of(asset.asset_type, asset.sector) in sectors)
            and (text in asset.symbol.lower() or text in asset.name.lower()))


def _metrics(holdings: list[Holding], realized: list[float | None], dividends: float,
             cash: float, base: str) -> list:
    priced = [h for h in holdings if h.gain is not None]
    value = _sum(h.value for h in holdings)
    cost, gain = _sum(h.cost for h in priced), _sum(h.gain for h in priced)
    change = _sum(h.day_change for h in holdings)
    before = value - change
    unpriced = sum(h.value is None for h in holdings)
    return [
        metric_card("wallet", "Value", format_money(value, base),
                    meta_left=f"{len({h.symbol for h in holdings})} securities",
                    meta_right=f"{unpriced} without price" if unpriced else
                    f"{format_money(value + cash, base)} with cash" if cash else None),
        metric_card("coins", "Invested", format_money(_sum(h.cost for h in holdings), base),
                    meta_left="Purchase cost of the open positions"),
        metric_card("trending-up", "Open gain", format_money(gain, base, signed=True), gain_class(gain),
                    meta_left=_percent(gain / cost * 100) if cost else None),
        metric_card("circle-check", "Realized gain", format_money(_sum(realized), base, signed=True),
                    gain_class(_sum(realized)), meta_left=f"Sales: {len(realized)}, before tax",
                    meta_right=f"Dividends: {format_money(dividends, base, signed=True)}" if dividends else None),
        metric_card("activity", "Last session", format_money(change, base, signed=True), gain_class(change),
                    meta_left=_percent(change / before * 100) if before else None),
    ]


def _day_percent(holding: Holding) -> float | None:
    """Change of the price since the previous close, in percent."""
    if holding.day_change is None or not (before := holding.value - holding.day_change):
        return None
    return holding.day_change / before * 100


def _highlights(holdings: list[Holding]) -> list:
    """Which holdings stand out: size, last session and gain. Empty with fewer than two prices."""
    held = [h for h in combine_brokers(holdings) if h.value]
    if len(held) < 2:
        return []
    total = sum(h.value for h in held)
    largest = max(held, key=lambda h: h.value)
    top_sector, sector_value = next(iter(sector_values(held).items()))

    def ends(icon_name, label, figure):
        ranked = sorted(((figure(h), h) for h in held if figure(h) is not None), key=lambda item: -item[0])
        if len(ranked) < 2:
            return []
        (best, first), (worst, last) = ranked[0], ranked[-1]
        return [metric_card(icon_name, f"{label}: {end}", _percent(value), gain_class(value, 1),
                            meta_left=html.Span(h.name, title=h.name))
                for end, value, h in (("best", best, first), ("weakest", worst, last))]

    return [
        metric_card("layers", "Largest position", _percent(largest.value / total * 100, signed=False),
                    meta_left=html.Span(largest.name, title=largest.name),
                    meta_right=html.Span(f"Spread like {effective_positions(held):.1f} equal positions",
                                         title=f"Largest sector: {top_sector}, {sector_value / total:.0%}")),
        *ends("activity", "Last session", _day_percent),
        *ends("trending-up", "Open gain", lambda h: h.gain_pct),
    ]


def _day_change(holding: Holding) -> html.Span | None:
    """Change of the price since the previous close."""
    if (change := _day_percent(holding)) is None:
        return None
    return html.Span(_percent(change), className=gain_class(holding.day_change),
                     title="Last session")


def _holdings_table(holdings: list[Holding], total: float, base: str, empty: bool = False):
    if not holdings:
        if empty:
            text = "No holdings yet. Add your first purchase, or paste or import a list from your broker."
            # Opens the form like the button of a holding, without a symbol
            button = dbc.Button(icon_text("plus", "Add first purchase"), color="primary", size="sm", id={
                "type": "portfolio-trade", "action": "buy", "symbol": "", "broker": ""})
        else:
            text = "No holding matches the filter, or everything was sold."
            button = dbc.Button("Clear filter", color="secondary", size="sm", outline=True,
                                id={"type": "portfolio-filter-clear", "index": 0})
        return html.Div([icon("briefcase"), html.Div(text), button], className="empty-note")
    rows = []
    for h in holdings:
        share = h.value / total * 100 if h.value and total else None
        average = format_money(h.cost / h.quantity if h.cost is not None else None, base)
        rows.append(html.Tr([
            _security(h.symbol, h.name, h.prediction_ticker),
            html.Td(", ".join(h.brokers), className="text-nowrap"),
            html.Td([html.Div(plain_number(round(h.quantity, 8))),
                     html.Small(f"avg. {average}", className="text-muted")]),
            html.Td([html.Div(format_money(h.price, h.currency) if h.price else "N/A"),
                     html.Small(_day_change(h))]),
            html.Td(format_money(h.value, base), className="cell-name"),
            html.Td([html.Div(_percent(share, signed=False)),
                     dbc.Progress(value=share or 0, className="share-bar")]),
            html.Td([html.Div(format_money(h.gain, base, signed=True)),
                     html.Small(_percent(h.gain_pct))], className=gain_class(h.gain)),
            html.Td(f"{h.first_bought:%Y-%m-%d}", className="text-muted text-nowrap"),
            html.Td(html.Div([_trade_button("buy", h), _trade_button("sell", h)], className="table-actions")),
        ]))
    return stack_on_phones(
        _table(["Security", "Broker", "Quantity", "Price", "Value", "Share", "Gain", "Since", ""], rows), "Security", "")


def _bars(title: str, values: dict[str, float], base: str) -> html.Div:
    """Shares as labelled bars, largest first."""
    total = sum(values.values())
    return html.Div([
        html.Div(title, className="field-label mt-2"),
        *(html.Div([
            html.Div([html.Span(name), html.Strong(
                f"{format_money(value, base)}  ({value / total * 100:.0f}%)")], className="kv-row border-0 pb-0"),
            dbc.Progress(value=value / total * 100),
        ]) for name, value in sorted(values.items(), key=lambda item: -item[1])),
    ])


def _allocation(holdings: list[Holding], base: str):
    """Distribution over brokers, sectors and currencies; takes one holding per broker."""
    priced = [h for h in holdings if h.value]
    if not priced:
        return html.Div("Nothing to show yet.", className="text-muted")
    brokers, currencies = {}, {}
    for h in priced:
        brokers[h.brokers[0]] = brokers.get(h.brokers[0], 0.0) + h.value
        currencies[h.currency] = currencies.get(h.currency, 0.0) + h.value
    return html.Div([
        _bars("By broker", brokers, base),
        _bars("By sector", sector_values(priced), base),
        _bars("By trading currency", currencies, base),
    ])


def _last_days(frame, period: str | None):
    """The part of the history that the chart shows."""
    days = _PERIODS.get(period)
    return frame if days is None or frame.empty else frame[frame.index >= frame.index[-1] - timedelta(days=days)]


def _history_figure(frame, base: str) -> go.Figure:
    if frame.empty:
        return message_figure("Nothing to show yet")
    if len(frame) < 2:
        return message_figure("No past prices for these holdings")
    # Without the cost it is the past of today's holdings, not of the portfolio
    actual = "cost" in frame
    fig = go.Figure(go.Scatter(x=frame.index, y=frame["value"], name="Value" if actual else "Today's holdings",
                               line={"color": ACCENT, "width": 2}))
    if actual:
        fig.add_scatter(x=frame.index, y=frame["cost"], name="Invested",
                        line={"color": "#929aa1", "width": 1.5, "dash": "dot"})
    if frame["benchmark"].notna().any():
        fig.add_scatter(x=frame.index, y=frame["benchmark"], name="Same money in MSCI World",
                        line={"color": "#e5b04a", "width": 1.5})
    fig.update_traces(hovertemplate=f"%{{y:,.2f}} {base}")
    return apply_dark_theme(fig, hovermode="x unified", legend={"orientation": "h", "y": 1.02, "yanchor": "bottom"},
                            yaxis={"tickformat": ",.0f", "ticksuffix": f" {base}"},
                            margin={"l": 80, "r": 20, "t": 16, "b": 40})


def _years_table(years: dict, base: str):
    if not years:
        return html.Div("No sales or dividends yet.", className="text-muted p-3")
    return _table(["Year", "Gain from sales", "Dividends after tax", "Total"], [
        html.Tr([html.Td(year), *(
            html.Td(format_money(amount, base, signed=True), className=gain_class(amount))
            for amount in (gain, paid, gain + paid))])
        for year, (gain, paid) in years.items()
    ])


def _cash_list(portfolio, brokers):
    entries = [entry for entry in portfolio.cash if not brokers or entry.broker in brokers]
    return html.Div([
        html.Div([html.Span(entry.broker), html.Strong(format_money(float(entry.amount), entry.currency))],
                 className="kv-row") for entry in entries
    ], className="kv-grid") if entries else None


def _trades_table(portfolio, trades: list):
    if not trades:
        return html.Div("No trades.", className="text-muted p-3")
    sales = {sale.transaction_id: sale for sale in portfolio.ledger.sales}
    rows = []
    for t in sorted(trades, key=lambda t: (t.traded_on, t.created_at), reverse=True):
        gain = portfolio.realized_gain(sales[t.transaction_id]) if t.kind == "sell" else None
        total = float(t.quantity * t.price + (t.fee if t.kind == "buy" else -t.fee))
        label, color = _KINDS[t.kind]
        quantity = {"dividend": "", "split": f"{plain_number(t.quantity)} : 1"}.get(
            t.kind, plain_number(t.quantity))
        rows.append(html.Tr([
            html.Td(f"{t.traded_on:%Y-%m-%d}"),
            html.Td(dbc.Badge(label, color=color)),
            _security(t.symbol, portfolio.assets[t.symbol].name,
                      portfolio.assets[t.symbol].prediction_ticker),
            html.Td(t.broker),
            html.Td(quantity),
            html.Td(format_money(float(t.price), t.currency) if t.kind != "split" else ""),
            html.Td(format_money(float(t.fee), t.currency) if t.fee else ""),
            html.Td(format_money(total, t.currency) if t.kind != "split" else ""),
            html.Td(format_money(gain, portfolio.base, signed=True) if t.kind == "sell" else "",
                    className=gain_class(gain)),
            html.Td(t.note or "", className="text-muted"),
            html.Td(dbc.Button("Edit", size="sm", color="secondary", outline=True,
                               id={"type": "portfolio-edit", "index": str(t.transaction_id)})),
        ]))
    return stack_on_phones(_table(["Date", "Type", "Security", "Broker", "Quantity", "Price", "Fee", "Total",
                                   "Realized gain", "Note", ""], rows), "Security", "")
