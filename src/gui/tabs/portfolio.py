"""
Portfolio Tab - The user's own holdings, trades and what the news suggest for them
"""

import base64
import binascii
import re
from datetime import date, timedelta

import dash
import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import ALL, Input, Output, State, ctx, dcc, html
from dash.exceptions import PreventUpdate
from sqlalchemy import select

from src.gui.components import metric_card
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.company_logos import company_logo
from src.gui.utils.icons import direction_icon, icon, icon_text
from src.gui.utils.plot_theme import (
    ACCENT,
    OVERVIEW_CONFIG,
    apply_dark_theme,
    loading_figure,
    message_figure,
)
from src.gui.utils.price_format import format_money
from src.gui.utils.ticks import live_callback, tab_tick
from src.models.database import get_scoped_session
from src.models.portfolio import PortfolioAsset, PortfolioTransaction
from src.services.market_data import market_data
from src.services.portfolio_advice import (
    BUY_SCORE,
    HIT_RATE_DAYS,
    MIN_SCORED,
    REDUCE_SCORE,
    SECTOR_FUNDS,
    Limits,
    advise,
    effective_positions,
    find_ideas,
    load_headlines,
    load_hit_rate,
    load_signals,
    sector_values,
    signals_fail,
)
from src.services.portfolio_csv import export_trades, import_rows, read_rows
from src.services.portfolio_ledger import (
    CURRENCIES,
    PortfolioInputError,
    complete_amounts,
    delete_transaction,
    normalize_symbol,
    plain_number,
    save_transaction,
    set_cash,
)
from src.services.portfolio_valuation import (
    Holding,
    combine_brokers,
    load_portfolio,
    quote_price,
    results_by_year,
    sector_of,
    unrecorded_splits,
    unusual_price,
    value_history,
)

TAB = "portfolio"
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


# ============================================================================
# LAYOUT
# ============================================================================

def _field(label: str, component, **width) -> dbc.Col:
    return dbc.Col([html.Label(label, className="field-label"), component], **width)


def _number(component_id: str, **props) -> dcc.Input:
    return dcc.Input(id=component_id, type="number", min=0, step="any",
                     className="form-control form-control-sm w-100", **props)


def _saved(**props) -> dict:
    """Properties of a control that keeps its value in this browser."""
    return {"persistence": True, "persistence_type": "local", **props}


def _card(icon_name: str, title: str, body, tools=None, **props) -> dbc.Card:
    return dbc.Card([
        dbc.CardHeader([html.H6(icon_text(icon_name, title)), tools]),
        *(body if isinstance(body, list) else [body]),
    ], className="mb-3", **props)


def _trade_modal() -> dbc.Modal:
    return dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle("Add trade", id="portfolio-modal-title")),
        dbc.ModalBody([
            dbc.Row([
                _field("Type", dcc.Dropdown(
                    id="portfolio-kind", clearable=False, value="buy",
                    options=[{"label": label, "value": kind} for kind, (label, _) in _KINDS.items()],
                ), width=6),
                _field("Date", dcc.Input(
                    id="portfolio-date", type="date", className="form-control form-control-sm w-100",
                ), width=6),
                _field("Symbol or ISIN", dcc.Input(
                    id="portfolio-symbol", placeholder="AAPL, SAP.DE, IE00B4L5Y983",
                    className="form-control form-control-sm w-100",
                ), width=6),
                _field("Broker", dcc.Input(
                    id="portfolio-broker", list="portfolio-broker-names", placeholder="Trade Republic",
                    className="form-control form-control-sm w-100",
                ), width=6),
                dbc.Col(html.Small(_KIND_HELP["buy"], id="portfolio-kind-help", className="text-muted"),
                        width=12),
                _field("Quantity", _number("portfolio-quantity"), width=4),
                _field("Price per share", _number("portfolio-price"), width=4),
                _field("Amount before fee", _number("portfolio-amount"), width=4),
                _field("Currency", dcc.Dropdown(
                    id="portfolio-trade-currency", options=list(CURRENCIES), value="EUR", clearable=False,
                ), width=4),
                _field("Fee", _number("portfolio-fee"), width=4),
                _field("News ticker (optional)", dcc.Input(
                    id="portfolio-prediction-ticker", placeholder="SAP for SAP.DE",
                    className="form-control form-control-sm w-100",
                ), width=4),
                _field("Note (optional)", dcc.Input(
                    id="portfolio-note", maxLength=300, className="form-control form-control-sm w-100",
                ), width=12),
            ], className="g-2"),
            html.Datalist(id="portfolio-broker-names"),
            html.Div(id="portfolio-form-error", className="mt-3"),
        ]),
        dbc.ModalFooter([
            html.Div(dcc.ConfirmDialogProvider(
                dbc.Button(icon_text("trash-2", "Delete"), color="danger", outline=True, size="sm"),
                id="portfolio-delete", message="Delete this trade? This cannot be undone.",
            ), id="portfolio-delete-area", className="me-auto"),
            dbc.Button("Cancel", id="portfolio-cancel", color="secondary", size="sm"),
            dbc.Button("Save", id="portfolio-save", color="primary", size="sm"),
        ]),
    ], id="portfolio-modal", is_open=False, backdrop="static")


def create_layout():
    """Create portfolio tab layout"""
    return html.Div([
        dcc.Store(id="portfolio-changed", data=0),
        dcc.Store(id="portfolio-edit-id"),
        _trade_modal(),
        dbc.Container([
            html.Div([
                html.Span("Your holdings at all brokers, calculated from your trades.",
                          className="text-muted small"),
                html.Div([
                    dcc.Upload(dbc.Button(icon_text("upload", "Import CSV"), color="secondary", size="sm",
                                          outline=True, title=(
                                              "Columns: date, type, symbol or ISIN, broker, quantity, price, "
                                              "amount, fee, currency, note. German headers work as well.")),
                               id="portfolio-import", accept=".csv,text/csv", max_size=2_000_000),
                    dbc.Button(icon_text("download", "Export CSV"), id="portfolio-export",
                               color="secondary", size="sm", outline=True),
                    dbc.Button(icon_text("plus", "Add trade"), id="portfolio-add", color="primary", size="sm"),
                ], className="card-tools"),
                dcc.Download(id="portfolio-download"),
            ], className="page-bar"),
            html.Div(id="portfolio-status"),
            html.Div(id="portfolio-splits"),
            dbc.Card(dbc.CardBody(dbc.Row([
                _field("Broker", dcc.Dropdown(
                    id="portfolio-filter-broker", multi=True, placeholder="All brokers", **_saved(),
                ), width=12, md=4),
                _field("Sector", dcc.Dropdown(
                    id="portfolio-filter-sector", multi=True, placeholder="All sectors", **_saved(),
                ), width=12, md=3),
                _field("Name or symbol", dcc.Input(
                    id="portfolio-filter-text", debounce=0.4, placeholder="Search",
                    className="form-control form-control-sm w-100",
                ), width=6, md=3),
                _field("Show values in", dcc.Dropdown(
                    id="portfolio-base", options=list(CURRENCIES), value="EUR", clearable=False, **_saved(),
                ), width=6, md=2),
            ], className="g-2"), className="filter-bar"), className="mb-3"),
            html.Div(id="portfolio-metrics", className="metric-grid metric-grid-5 load-area mb-3"),
            _card("briefcase", "Holdings",
                  html.Div(id="portfolio-holdings", className="table-responsive load-area"),
                  html.Div([
                      dbc.Switch(id="portfolio-combine", label="Combine brokers", value=True, **_saved()),
                      html.Div(dcc.Dropdown(
                          id="portfolio-sort", clearable=False, searchable=False, value="value",
                          options=[{"label": f"Sort: {label}", "value": key}
                                   for key, (label, _) in _SORTINGS.items()], **_saved(),
                      ), className="sort-select"),
                  ], className="card-tools")),
            dbc.Row([
                dbc.Col(_card("chart-line", "Value over time", dbc.CardBody([
                    dcc.Graph(id="portfolio-history", figure=loading_figure(),
                              config=OVERVIEW_CONFIG, style={"height": "360px"}),
                    html.Small(id="portfolio-history-note", className="text-muted"),
                ]), html.Div(dbc.RadioItems(
                    id="portfolio-period", options=list(_PERIODS), value="All", className="btn-group",
                    inputClassName="btn-check", labelClassName="btn btn-sm btn-outline-secondary",
                    labelCheckedClassName="active", **_saved(),
                ), className="card-tools period-select")), width=12, lg=7),
                dbc.Col(_card("layers", "Allocation", dbc.CardBody(
                    html.Div(id="portfolio-allocation", className="load-area"),
                )), width=12, lg=5),
            ]),
            _card("lightbulb", "Suggestions from the news", [
                dbc.CardBody(dbc.Row([
                    _field("Money to invest", _number("portfolio-budget", value=0, debounce=0.6, **_saved()),
                           width=6, md=3),
                    _field("Limit per stock (%)", dcc.Input(
                        id="portfolio-limit-position", type="number", min=1, max=100, value=10, debounce=0.6,
                        className="form-control form-control-sm w-100", **_saved(),
                    ), width=6, md=3),
                    _field("Limit per sector (%)", dcc.Input(
                        id="portfolio-limit-sector", type="number", min=1, max=100, value=30, debounce=0.6,
                        className="form-control form-control-sm w-100", **_saved(),
                    ), width=6, md=3),
                ], className="g-2"), className="filter-bar"),
                dbc.CardBody(html.Div(id="portfolio-advice", className="load-area")),
            ]),
            dbc.Row([
                dbc.Col(
                    _card("calendar", "Result by year",
                          html.Div(id="portfolio-years", className="table-responsive load-area")), width=12, lg=6),
                dbc.Col(
                    _card("wallet", "Cash", dbc.CardBody([
                        dbc.Row([
                            _field("Broker", dcc.Input(
                                id="portfolio-cash-broker", list="portfolio-broker-names",
                                className="form-control form-control-sm w-100",
                            ), width=12, md=4),
                            _field("Balance", _number("portfolio-cash-amount"), width=5, md=3),
                            _field("Currency", dcc.Dropdown(
                                id="portfolio-cash-currency", options=list(CURRENCIES), value="EUR", clearable=False,
                            ), width=4, md=2),
                            dbc.Col(dbc.Button("Save", id="portfolio-cash-save", color="secondary", size="sm",
                                               outline=True), width=3, md=2, className="align-self-end"),
                        ], className="g-2"),
                        html.Div(id="portfolio-cash-error", className="mt-2"),
                        html.Div(id="portfolio-cash", className="mt-2"),
                        html.Small("Trades do not change these balances. Enter 0 to remove one.",
                                   className="text-muted"),
                    ])), width=12, lg=6),
            ]),
            _card("history", "Trades",
                  html.Div(id="portfolio-trades", className="table-responsive load-area",
                           style={"maxHeight": "420px"})),
        ], fluid=True),
    ])


# ============================================================================
# RENDERING
# ============================================================================

def _tone(amount: float | None) -> str:
    """Text color of a gain or loss."""
    if amount is None or round(amount, 2) == 0:
        return ""
    return "text-success" if amount > 0 else "text-danger"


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


def _sum(values) -> float:
    return sum(value for value in values if value is not None)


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
        metric_card("trending-up", "Open gain", format_money(gain, base, signed=True), _tone(gain),
                    meta_left=_percent(gain / cost * 100) if cost else None),
        metric_card("circle-check", "Realized gain", format_money(_sum(realized), base, signed=True),
                    _tone(_sum(realized)), meta_left=f"Sales: {len(realized)}, before tax",
                    meta_right=f"Dividends: {format_money(dividends, base, signed=True)}" if dividends else None),
        metric_card("activity", "Last session", format_money(change, base, signed=True), _tone(change),
                    meta_left=_percent(change / before * 100) if before else None),
    ]


def _trade_button(action: str, holding: Holding) -> dbc.Button:
    label, icon_name = ("Buy", "plus") if action == "buy" else ("Sell", "wallet")
    return dbc.Button(icon_text(icon_name, label), size="sm", color="secondary", outline=True, id={
        "type": "portfolio-trade", "action": action, "symbol": holding.symbol,
        # Shares are sold from one account; with several the user has to choose
        "broker": holding.brokers[0] if len(holding.brokers) == 1 else "",
    })


def _day_change(holding: Holding) -> html.Span | None:
    """Change of the price since the previous close."""
    if holding.day_change is None or not (before := holding.value - holding.day_change):
        return None
    return html.Span(_percent(holding.day_change / before * 100), className=_tone(holding.day_change),
                     title="Last session")


def _holdings_table(holdings: list[Holding], total: float, base: str, empty: bool = False):
    if not holdings:
        if empty:
            text = "No holdings yet. Add your first purchase, or import a list from your broker."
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
                     html.Small(_percent(h.gain_pct))], className=_tone(h.gain)),
            html.Td(f"{h.first_bought:%Y-%m-%d}", className="text-muted text-nowrap"),
            html.Td(html.Div([_trade_button("buy", h), _trade_button("sell", h)], className="table-actions")),
        ]))
    return _table(["Security", "Broker", "Quantity", "Price", "Value", "Share", "Gain", "Since", ""], rows)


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
    if len(frame) < 2:
        return message_figure("The chart starts the day after your first purchase")
    fig = go.Figure([
        go.Scatter(x=frame.index, y=frame["value"], name="Value", line={"color": ACCENT, "width": 2}),
        go.Scatter(x=frame.index, y=frame["cost"], name="Invested",
                   line={"color": "#8f9bb0", "width": 1.5, "dash": "dot"}),
    ])
    if frame["benchmark"].notna().any():
        fig.add_scatter(x=frame.index, y=frame["benchmark"], name="Same money in MSCI World",
                        line={"color": "#e5b04a", "width": 1.5})
    fig.update_traces(hovertemplate=f"%{{y:,.2f}} {base}")
    return apply_dark_theme(fig, hovermode="x unified", legend={"orientation": "h", "y": 1.02, "yanchor": "bottom"},
                            yaxis={"tickformat": ",.0f", "ticksuffix": f" {base}"},
                            margin={"l": 80, "r": 20, "t": 16, "b": 40})


def _signal_cell(signal) -> html.Td:
    if signal is None:
        return html.Td("No recent news", className="text-muted text-nowrap")
    direction = "up" if signal.score >= BUY_SCORE else "down" if signal.score <= REDUCE_SCORE else "flat"
    return html.Td([direction_icon(direction), f" {signal.expected_return_pct:+.1f}%", html.Br(),
                    html.Small(f"{signal.predictions} predictions", className="text-muted")], className="text-nowrap")


def _headline_cell(headline) -> html.Td:
    if not headline:
        return html.Td(className="cell-fill")
    title, url = headline
    link = html.A(title, href=url, target="_blank", rel="noopener noreferrer", className="news-title") \
        if (url or "").startswith(("http://", "https://")) else title
    return html.Td(link, title=title, className="cell-fill")


def _advice_row(item, headlines: dict, limits: Limits, base: str) -> html.Tr:
    label, color = _ACTIONS[item.action]
    amount = {
        "buy": format_money(item.amount, base),
        "reduce": format_money(item.amount, base),
        "overweight": [format_money(item.amount, base), html.Br(),
                       html.Small(f"above your {limits.position:.0%} limit", className="text-muted")],
    }.get(item.action, "")
    return html.Tr([
        _security(item.holding.symbol, item.holding.name, item.holding.prediction_ticker),
        html.Td(dbc.Badge(label, color=color)),
        html.Td(amount, className="text-nowrap"),
        html.Td(f"{item.weight:.1%}"),
        _signal_cell(item.signal),
        _headline_cell(headlines.get(item.holding.prediction_ticker)),
    ])


def _hit_rate_note(count: int, rate: float | None) -> dbc.Alert:
    period = f"in the last {HIT_RATE_DAYS} days"
    if count < MIN_SCORED:
        return dbc.Alert(
            f"Only {count} predictions ended {period}. That is too few to tell whether these signals "
            "work, so treat the amounts as a starting point for your own research.", color="warning")
    text = f"{rate:.0%} of {count:,} predictions that ended {period} had the right direction."
    if signals_fail(count, rate):
        return dbc.Alert(f"{text} That is no better than a coin toss, so no amounts for purchases are shown.",
                         color="danger")
    return dbc.Alert(f"{text} The suggestions are rules of thumb, not investment advice.", color="info")


def _diversification(holdings: list[Holding], ideas: list, limits: Limits, budget: float) -> html.Div:
    sectors = sector_values(holdings)
    total = sum(sectors.values())
    if not total:
        return html.Div()
    notes = [f"Your {len([h for h in holdings if h.value])} securities are as spread out as "
             f"{effective_positions(holdings):.1f} equally large ones (a fund counts as one)."]
    notes += [
        f"{name} makes up {value / total:.0%}, more than your limit of {limits.sector:.0%}."
        for name, value in sectors.items()
        if name not in ("Funds", "Unknown") and value > limits.sector * (total + budget)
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
            _table(["Sector you do not hold", "Example fund", "Positive news signal"], [
                html.Tr([html.Td(name), html.Td(SECTOR_FUNDS[name]),
                         html.Td(", ".join(by_sector.get(name, [])) or "None", className="text-muted")])
                for name in missing
            ]),
            html.Small("The example funds are listed in the US. Brokers in the EU usually offer a UCITS "
                       "fund for the same sector instead.", className="text-muted"),
        ]) if missing else None,
    ])


def _advice(base: str, budget: float, limits: Limits):
    portfolio = load_portfolio(base)
    holdings, cash = combine_brokers(portfolio.holdings), portfolio.cash_value()
    with get_scoped_session() as db:
        signals = load_signals(db)
        hit_count, hit_rate = load_hit_rate(db)
    ideas = find_ideas(signals, holdings)
    failing = signals_fail(hit_count, hit_rate)
    if failing:
        budget = 0.0
    advice, orders = advise(holdings, signals, ideas, budget, limits)
    shown = [item.signal for item in advice if item.signal] + [idea.signal for idea in ideas]
    with get_scoped_session() as db:
        headlines = load_headlines(db, shown)

    spent = sum(orders.values()) + sum(item.amount for item in advice if item.action == "buy")
    if failing:
        money = ""
    elif budget <= 0:
        money = "Enter the money you want to invest to get amounts for purchases."
        if cash:
            money += f" You have {format_money(cash, base)} in cash."
    else:
        money = f"{format_money(spent, base)} of {format_money(budget, base)} is allocated."
        if budget - spent >= 0.01:
            money += (f" {format_money(budget - spent, base)} stays as cash, because no further "
                      "security has a positive signal within your limits.")
    if 0 < cash < budget:
        money += f" That is more than the {format_money(cash, base)} you have in cash."
    return html.Div([
        _hit_rate_note(hit_count, hit_rate),
        html.P(f"{money} This section always covers all brokers, whatever the filter above says.",
               className="small text-muted"),
        html.Div([
            html.H6("Your holdings"),
            html.Div(_table(
                ["Security", "Suggestion", "Amount", "Share", "News signal", "Latest article"],
                [_advice_row(item, headlines, limits, base) for item in advice],
            ), className="table-responsive"),
        ]) if advice else None,
        html.H6("New positions", className="mt-3"),
        html.Div(_table(
            ["Security", "Sector", "Amount", "News signal", "Latest article"],
            [html.Tr([
                _security(idea.symbol, idea.signal.name),
                html.Td(idea.sector),
                html.Td(format_money(orders[idea.symbol], base) if idea.symbol in orders else "Watch",
                        className="cell-name" if idea.symbol in orders else "text-muted"),
                _signal_cell(idea.signal),
                _headline_cell(headlines.get(idea.symbol)),
            ]) for idea in ideas],
        ), className="table-responsive") if ideas else html.Div(
            "No security outside your portfolio has a positive signal at the moment.",
            className="text-muted small"),
        _diversification(holdings, ideas, limits, budget),
    ])


def _years_table(years: dict, base: str):
    if not years:
        return html.Div("No sales or dividends yet.", className="text-muted p-3")
    return _table(["Year", "Gain from sales", "Dividends after tax", "Total"], [
        html.Tr([html.Td(year), *(
            html.Td(format_money(amount, base, signed=True), className=_tone(amount))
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
                    className=_tone(gain)),
            html.Td(t.note or "", className="text-muted"),
            html.Td(dbc.Button("Edit", size="sm", color="secondary", outline=True,
                               id={"type": "portfolio-edit", "index": str(t.transaction_id)})),
        ]))
    return _table(["Date", "Type", "Security", "Broker", "Quantity", "Price", "Fee", "Total",
                   "Realized gain", "Note", ""], rows)


# ============================================================================
# CALLBACKS
# ============================================================================

def _limit(percent, default: float) -> float:
    return min(max(percent or default, 1), 100) / 100


def _find_symbol(text: str | None) -> tuple[str, dict | None]:
    """Symbol and quote for what the user typed, a symbol or an ISIN."""
    text = (text or "").strip().upper()
    if _ISIN.fullmatch(text):
        found = market_data.symbol_of_isin(text)
        if not found:
            raise PortfolioInputError("No security found for this ISIN. Enter its Yahoo symbol instead.")
        text = found
    symbol = normalize_symbol(text)
    return symbol, market_data.get_live_price(symbol)


def register_callbacks(app):
    """Register portfolio tab callbacks."""
    refresh = [tab_tick(TAB), Input("portfolio-changed", "data"), Input("portfolio-base", "value")]
    filters = [Input("portfolio-filter-broker", "value"), Input("portfolio-filter-sector", "value"),
               Input("portfolio-filter-text", "value")]

    @live_callback(
        app,
        [Output("portfolio-metrics", "children"), Output("portfolio-holdings", "children"),
         Output("portfolio-allocation", "children"), Output("portfolio-trades", "children"),
         Output("portfolio-cash", "children"), Output("portfolio-years", "children"),
         Output("portfolio-filter-broker", "options"), Output("portfolio-filter-sector", "options"),
         Output("portfolio-broker-names", "children")],
        [*refresh, *filters, Input("portfolio-combine", "value"), Input("portfolio-sort", "value")],
        prevent_initial_call=True,
    )
    def update_overview(_tick, _changed, base, brokers, sectors, text, combine, sort_by):
        portfolio = load_portfolio(base)
        holdings = _filter(portfolio.holdings, brokers, sectors, text)
        selected = (brokers, sectors, text)
        sales = [item for item in portfolio.ledger.sales if _trade_matches(portfolio, item, *selected)]
        payments = [item for item in portfolio.ledger.dividends if _trade_matches(portfolio, item, *selected)]
        realized = [portfolio.realized_gain(sale) for sale in sales]
        dividends = _sum(portfolio.dividend_value(item) for item in payments)
        trades = [t for t in portfolio.transactions if _trade_matches(portfolio, t, *selected)]
        # Chosen values stay in the options, or the dropdown could not clear them
        broker_names = sorted({item.broker for item in (*portfolio.transactions, *portfolio.cash)}
                              | set(brokers or []))
        sector_names = sorted({h.sector for h in portfolio.holdings} | set(sectors or []))
        return (
            # Cash has no sector or name
            _metrics(holdings, realized, dividends,
                     0.0 if sectors or text else portfolio.cash_value(brokers), base),
            _holdings_table(_sorted(combine_brokers(holdings) if combine else holdings, sort_by),
                            _sum(h.value for h in holdings), base, empty=not portfolio.transactions),
            _allocation(holdings, base),
            _trades_table(portfolio, trades),
            _cash_list(portfolio, brokers),
            _years_table(results_by_year(portfolio, sales, payments), base),
            broker_names, sector_names, [html.Option(value=name) for name in broker_names],
        )

    @live_callback(
        app, [Output("portfolio-history", "figure"), Output("portfolio-history-note", "children"),
              Output("portfolio-splits", "children")],
        [*refresh, *filters, Input("portfolio-period", "value")], prevent_initial_call=True,
    )
    def update_history(_tick, _changed, base, brokers, sectors, text, period):
        portfolio = load_portfolio(base)
        symbols = None
        if sectors or text:
            symbols = {t.symbol for t in portfolio.transactions
                       if _trade_matches(portfolio, t, brokers, sectors, text)}
        frame, missing = value_history(portfolio, set(brokers or []), symbols)
        note = "Past prices are adjusted for dividends and splits."
        if missing:
            note += f" Without past prices, and therefore left out: {', '.join(missing)}."
        splits = [
            html.Li(f"{symbol} at {broker}: {ratio:g} : 1 on {day}")
            for symbol, broker, day, ratio in unrecorded_splits(portfolio)
        ]
        warning = dbc.Alert([
            "Your purchases look like the numbers from before a stock split. Add a trade of the type Split, "
            "or the value of these holdings is wrong:", html.Ul(splits),
        ], color="warning") if splits else None
        return _history_figure(_last_days(frame, period), base), note, warning

    @live_callback(
        app, Output("portfolio-advice", "children"),
        [*refresh, Input("portfolio-budget", "value"), Input("portfolio-limit-position", "value"),
         Input("portfolio-limit-sector", "value")],
        prevent_initial_call=True,
    )
    def update_advice(_tick, _changed, base, budget, position, sector):
        return _advice(base, max(budget or 0, 0), Limits(_limit(position, 10), _limit(sector, 30)))

    @app.callback(
        [Output("portfolio-filter-broker", "value"), Output("portfolio-filter-sector", "value"),
         Output("portfolio-filter-text", "value")],
        Input({"type": "portfolio-filter-clear", "index": ALL}, "n_clicks"), prevent_initial_call=True,
    )
    def clear_filter(clicks):
        # The button triggers this without a click when it appears
        if not any(clicks):
            raise PreventUpdate
        return None, None, ""

    form = ["kind", "date", "symbol", "broker", "quantity", "price", "amount", "trade-currency",
            "fee", "prediction-ticker", "note"]

    @app.callback(
        [Output("portfolio-modal", "is_open"), Output("portfolio-modal-title", "children"),
         Output("portfolio-edit-id", "data"), Output("portfolio-delete-area", "style"),
         Output("portfolio-form-error", "children"),
         *(Output(f"portfolio-{name}", "value") for name in form)],
        [Input("portfolio-add", "n_clicks"),
         Input({"type": "portfolio-trade", "action": ALL, "symbol": ALL, "broker": ALL}, "n_clicks"),
         Input({"type": "portfolio-edit", "index": ALL}, "n_clicks")],
        State("portfolio-base", "value"),
        prevent_initial_call=True,
    )
    @safe_callback()
    def open_form(_add, _trade, _edit, base):
        # Buttons that were just drawn trigger the callback without a click
        if not ctx.triggered or not ctx.triggered[0]["value"]:
            raise PreventUpdate
        source = ctx.triggered_id
        values = dict.fromkeys(form) | {"kind": "buy", "date": date.today().isoformat(), "trade-currency": base}
        title, edit_id = "Add trade", None
        with get_scoped_session() as db:
            if isinstance(source, dict) and source["type"] == "portfolio-edit":
                title, edit_id = "Edit trade", source["index"]
                item = db.get(PortfolioTransaction, edit_id)
                if item is None:
                    raise PreventUpdate
                values |= {
                    "kind": item.kind, "date": item.traded_on.isoformat(), "symbol": item.symbol,
                    "broker": item.broker,
                    "quantity": float(item.quantity) if item.kind != "dividend" else None,
                    "price": float(item.price) if item.kind in ("buy", "sell") else None,
                    "amount": float(item.price) if item.kind == "dividend" else None,
                    "fee": float(item.fee) or None, "trade-currency": item.currency, "note": item.note,
                }
            elif isinstance(source, dict):
                latest = db.scalar(
                    select(PortfolioTransaction).where(PortfolioTransaction.symbol == source["symbol"])
                    .order_by(PortfolioTransaction.traded_on.desc()).limit(1))
                values |= {"kind": source["action"], "symbol": source["symbol"],
                           "broker": source["broker"] or None}
                if latest:
                    values["trade-currency"] = latest.currency
            if values["symbol"] and (asset := db.get(PortfolioAsset, values["symbol"])):
                values["prediction-ticker"] = asset.prediction_ticker
        delete_style = {} if edit_id else {"display": "none"}
        return True, title, edit_id, delete_style, None, *(values[name] for name in form)

    @app.callback(
        [Output("portfolio-modal", "is_open", allow_duplicate=True),
         Output("portfolio-form-error", "children", allow_duplicate=True),
         Output("portfolio-status", "children"), Output("portfolio-changed", "data")],
        [Input("portfolio-save", "n_clicks"), Input("portfolio-delete", "submit_n_clicks"),
         Input("portfolio-cancel", "n_clicks")],
        [State("portfolio-edit-id", "data"), State("portfolio-changed", "data"),
         *(State(f"portfolio-{name}", "value") for name in form)],
        prevent_initial_call=True,
    )
    def submit_form(save, delete, cancel, edit_id, changed, *values):
        keep = dash.no_update
        if not (save or delete or cancel):
            raise PreventUpdate
        if ctx.triggered_id == "portfolio-cancel":
            return False, None, keep, keep
        try:
            if ctx.triggered_id == "portfolio-delete":
                with get_scoped_session() as db:
                    delete_transaction(db, edit_id)
                status = dbc.Alert("Trade deleted.", color="success", duration=4000)
            else:
                data = dict(zip(form, values, strict=True))
                symbol, quote = _find_symbol(data["symbol"])
                with get_scoped_session() as db:
                    item = save_transaction(
                        db, symbol=symbol, broker=data["broker"], kind=data["kind"],
                        traded_on=data["date"], quantity=data["quantity"], price=data["price"],
                        amount=data["amount"], fee=data["fee"], currency=data["trade-currency"],
                        note=data["note"], quote=quote,
                        # Left empty, it removes the ticker only when editing
                        prediction_ticker=data["prediction-ticker"] or ("" if edit_id else None),
                        transaction_id=edit_id,
                    )
                    trade = (float(item.price), item.currency, item.traded_on)
                warning = unusual_price(quote, symbol, *trade) if data["kind"] in ("buy", "sell") else None
                if warning:
                    status = dbc.Alert(f"Saved, but please check. {warning}", color="warning", dismissable=True)
                elif quote_price(quote):
                    status = dbc.Alert(f"Saved: {quote['name']} ({symbol}).", color="success", duration=5000)
                else:
                    status = dbc.Alert(
                        f"Saved, but there is no price for {symbol} at the moment. If it stays like this, "
                        "check the symbol: shares on Xetra end in .DE.", color="warning", dismissable=True)
        except PortfolioInputError as error:
            return keep, dbc.Alert(str(error), color="danger", className="mb-0"), keep, keep
        return False, None, status, (changed or 0) + 1

    @app.callback(
        [Output("portfolio-kind-help", "children"), Output("portfolio-quantity", "disabled"),
         Output("portfolio-price", "disabled"), Output("portfolio-amount", "disabled"),
         Output("portfolio-fee", "disabled")],
        Input("portfolio-kind", "value"), prevent_initial_call=True,
    )
    def adapt_form(kind):
        dividend, split = kind == "dividend", kind == "split"
        return _KIND_HELP[kind], dividend, dividend or split, split, split

    @app.callback(
        [Output("portfolio-status", "children", allow_duplicate=True),
         Output("portfolio-changed", "data", allow_duplicate=True),
         Output("portfolio-import", "contents")],
        Input("portfolio-import", "contents"), State("portfolio-changed", "data"),
        prevent_initial_call=True,
    )
    def import_csv(contents, changed):
        if not contents:
            raise PreventUpdate
        try:
            rows = read_rows(base64.b64decode(contents.partition(",")[2], validate=True))
            # Every symbol is looked up once, whatever the number of its trades
            found = {text: _find_symbol(text) for text in sorted({row["symbol"] for _, row in rows})}
            for _, row in rows:
                row["symbol"] = found[row["symbol"]][0]
            quotes = {symbol: quote for symbol, quote in found.values() if quote}
            with get_scoped_session() as db:
                stored, skipped = import_rows(db, rows, quotes)
        except (PortfolioInputError, binascii.Error) as error:
            # Cleared, so that the corrected file can be chosen again
            return dbc.Alert(f"Nothing was imported. {error}", color="danger", dismissable=True), \
                dash.no_update, None
        unpriced = sorted({symbol for symbol, quote in found.values() if not quote_price(quote)})
        text = f"Trades imported: {stored}. Already known and skipped: {skipped}."
        warnings = []
        for _, row in rows:
            if row["kind"] in ("buy", "sell"):
                _, price = complete_amounts(row["quantity"], row["price"], row["amount"])
                if warning := unusual_price(quotes.get(row["symbol"]), row["symbol"], float(price),
                                            row["currency"], row["traded_on"]):
                    warnings.append(warning)
        if len(warnings) > 5:
            warnings[5:] = [f"{len(warnings) - 5} more trades have unusual prices."]
        if unpriced:
            text += f" No price at the moment for: {', '.join(unpriced)}."
        content = [text, html.Ul([html.Li(line) for line in warnings])] if warnings else text
        return dbc.Alert(content, color="warning" if unpriced or warnings else "success", dismissable=True), \
            (changed or 0) + 1, None

    @app.callback(
        Output("portfolio-download", "data"), Input("portfolio-export", "n_clicks"),
        prevent_initial_call=True,
    )
    def export_csv(clicks):
        if not clicks:
            raise PreventUpdate
        with get_scoped_session() as db:
            content = export_trades(list(db.scalars(select(PortfolioTransaction))))
        return {"content": content, "filename": f"portfolio-{date.today().isoformat()}.csv"}

    @app.callback(
        [Output("portfolio-cash-error", "children"), Output("portfolio-cash-amount", "value"),
         Output("portfolio-changed", "data", allow_duplicate=True)],
        Input("portfolio-cash-save", "n_clicks"),
        [State("portfolio-cash-broker", "value"), State("portfolio-cash-amount", "value"),
         State("portfolio-cash-currency", "value"), State("portfolio-changed", "data")],
        prevent_initial_call=True,
    )
    def save_cash(clicks, broker, amount, currency, changed):
        if not clicks:
            raise PreventUpdate
        try:
            with get_scoped_session() as db:
                set_cash(db, broker=broker, currency=currency, amount=amount)
        except PortfolioInputError as error:
            return dbc.Alert(str(error), color="danger", className="mb-0"), dash.no_update, dash.no_update
        return None, None, (changed or 0) + 1
