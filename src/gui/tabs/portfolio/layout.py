"""Portfolio tab: layout and dialogs."""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.utils.icons import icon_text
from src.gui.utils.plot_theme import OVERVIEW_CONFIG, loading_figure
from src.services.market_crisis import STOCKS
from src.services.market_entry import MARKETS
from src.services.portfolio_crisis import MODES
from src.services.portfolio_ledger import CURRENCIES

from .common import _KIND_HELP, _KINDS, _PERIODS, _SORTINGS, DEFAULT_BASE


def _field(label: str, component, title: str | None = None, **width) -> dbc.Col:
    return dbc.Col([html.Label(label, className="field-label", title=title), component], **width)


def _number(component_id: str, **props) -> dcc.Input:
    return dcc.Input(id=component_id, type="number", min=0, step="any",
                     className="form-control form-control-sm w-100", **props)


def _trade_number(component_id: str) -> dcc.Input:
    """Text, because a number field of an English browser makes 125 of 12,5."""
    return dcc.Input(id=component_id, inputMode="decimal", autoComplete="off",
                     className="form-control form-control-sm w-100")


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
                _field("Quantity", _trade_number("portfolio-quantity"), width=4),
                _field("Price per share", _trade_number("portfolio-price"), width=4),
                _field("Amount before fee", _trade_number("portfolio-amount"), width=4),
                _field("Currency", dcc.Dropdown(
                    id="portfolio-trade-currency", options=list(CURRENCIES), value="EUR", clearable=False,
                ), width=4),
                _field("Fee", _trade_number("portfolio-fee"), width=4),
                _field("News ticker (optional)", dcc.Input(
                    id="portfolio-prediction-ticker", placeholder="SAP for SAP.DE",
                    className="form-control form-control-sm w-100",
                ), width=4),
                _field("Note (optional)", dcc.Input(
                    id="portfolio-note", maxLength=300, className="form-control form-control-sm w-100",
                ), width=12),
            ], className="g-2"),
            html.Div(id="portfolio-total", className="small mt-2", **{"aria-live": "polite"}),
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


def _paste_modal() -> dbc.Modal:
    return dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle("Paste a list of positions")),
        dbc.ModalBody([
            html.P("Enter one position per line with a name or ISIN and two numbers. Names are matched locally. "
                   "Enter the Yahoo symbol for any unmatched position.", className="small text-muted"),
            dbc.Row([
                _field("The two numbers are", dcc.Dropdown(
                    id="portfolio-paste-format", clearable=False, value="quantity",
                    options=[{"label": "Quantity and purchase price", "value": "quantity"},
                             {"label": "Gain in % and current value", "value": "gain"}],
                ), width=12, md=5),
                _field("Broker", dcc.Input(
                    id="portfolio-paste-broker", list="portfolio-broker-names",
                    className="form-control form-control-sm w-100",
                ), width=12, md=3),
                _field("Currency", dcc.Dropdown(
                    id="portfolio-paste-currency", options=list(CURRENCIES), value="EUR", clearable=False,
                ), width=5, md=2),
                _field("Bought on", dcc.Input(
                    id="portfolio-paste-date", type="date", className="form-control form-control-sm w-100",
                ), width=7, md=2),
                dbc.Col(dcc.Textarea(
                    id="portfolio-paste-text", className="form-control", style={"height": "150px"},
                    placeholder="Apple 2x 180,50\nMSCI World ETF 12,5x 98,20",
                ), width=12),
            ], className="g-2"),
            html.Div(id="portfolio-paste-error", className="mt-2"),
            html.Div(id="portfolio-paste-preview", className="table-responsive mt-2"),
        ]),
        dbc.ModalFooter([
            dbc.Button("Cancel", id="portfolio-paste-cancel", color="secondary", size="sm"),
            dbc.Button("Check", id="portfolio-paste-check", color="secondary", size="sm", outline=True),
            dbc.Button("Save all", id="portfolio-paste-save", color="primary", size="sm", disabled=True),
        ]),
    ], id="portfolio-paste-modal", is_open=False, size="xl", backdrop="static")


def _dates_modal() -> dbc.Modal:
    return dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle("Dates of your trades")),
        dbc.ModalBody([
            html.P("A pasted list gives all its purchases one date. Enter the days you really bought on, "
                   "and the value chart shows your own history.", className="small text-muted"),
            html.Div(id="portfolio-dates-error"),
            html.Div(id="portfolio-dates-rows", className="table-responsive", style={"maxHeight": "60vh"}),
        ]),
        dbc.ModalFooter([
            dbc.Button("Cancel", id="portfolio-dates-cancel", color="secondary", size="sm"),
            dbc.Button("Save", id="portfolio-dates-save", color="primary", size="sm"),
        ]),
    ], id="portfolio-dates-modal", is_open=False, size="lg", backdrop="static", scrollable=True)


def create_layout():
    """Create portfolio tab layout"""
    return html.Div([
        dcc.Store(id="portfolio-changed", data=0),
        dcc.Store(id="portfolio-edit-id"),
        _trade_modal(),
        _paste_modal(),
        _dates_modal(),
        dbc.Container([
            html.Div([
                html.Span("Your holdings at all brokers, calculated from your trades.",
                          className="text-muted small"),
                html.Div([
                    dbc.Button(icon_text("file-text", "Paste list"), id="portfolio-paste-open",
                               color="secondary", size="sm", outline=True),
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
                    id="portfolio-base", options=list(CURRENCIES), value=DEFAULT_BASE, clearable=False, **_saved(),
                ), width=6, md=2),
            ], className="g-2"), className="filter-bar"), className="mb-3"),
            html.Div(id="portfolio-metrics", className="metric-grid metric-grid-5 load-area mb-2"),
            html.Div(id="portfolio-highlights", className="metric-grid metric-grid-5 mb-3"),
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
            _card("triangle-alert", "Emergency mode", [
                dbc.CardBody(dbc.Row([
                    _field("Emergency mode", dbc.RadioItems(
                        id="portfolio-emergency-mode", value="auto", inline=True,
                        options=[{"label": label, "value": mode} for mode, label in MODES.items()], **_saved(),
                    ), width=12, md=4, title="Automatic turns it on when alarming news and a market shock come together."),
                    _field("Money you need within a year", _number(
                        "portfolio-emergency-needed", debounce=0.6, placeholder="Nothing", **_saved(),
                    ), width=12, md=3, title="This cash is not invested. In an emergency, what it does not cover is added "
                                                        "to the sales."),
                ], className="g-2"), className="filter-bar"),
                dbc.CardBody(html.Div(id="portfolio-emergency", className="load-area")),
            ]),
            _card("trending-down", "Buying at low prices",
                  dbc.CardBody(html.Div(id="portfolio-entry", className="load-area")),
                  html.Div(html.Div(dcc.Dropdown(
                      id="portfolio-entry-market", clearable=False, searchable=False, value=STOCKS,
                      options=[{"label": market.name, "value": symbol} for symbol, market in MARKETS.items()],
                      **_saved(),
                  ), className="sort-select"), className="card-tools")),
            _card("newspaper", "News about your holdings",
                  dbc.CardBody(html.Div(id="portfolio-news", className="load-area"),
                               className="py-1", style={"maxHeight": "360px", "overflowY": "auto"})),
            _card("lightbulb", "Suggestions from the news", [
                dbc.CardBody(dbc.Row([
                    _field("Money to invest", _number(
                        "portfolio-budget", debounce=0.6, placeholder="All your cash", **_saved(),
                    ), width=6, md=2),
                    _field("Limit per stock (%)", dcc.Input(
                        id="portfolio-limit-position", type="number", min=1, max=100, value=10, debounce=0.6,
                        className="form-control form-control-sm w-100", **_saved(),
                    ), width=6, md=2),
                    _field("Limit per sector (%)", dcc.Input(
                        id="portfolio-limit-sector", type="number", min=1, max=100, value=30, debounce=0.6,
                        className="form-control form-control-sm w-100", **_saved(),
                    ), width=6, md=2),
                    _field("Risk per stock (%)", dcc.Input(
                        id="portfolio-limit-risk", type="number", min=0.1, max=100, step="any", value=1,
                        debounce=0.6, className="form-control form-control-sm w-100", **_saved(),
                    ), width=6, md=2, title=(
                        "What a stock may cost you in a usual bad month, as a share of the portfolio. "
                        "Stocks with wild prices get smaller amounts.")),
                    _field("Fee per order", _number("portfolio-fee-order", value=0, debounce=0.6, **_saved()),
                           width=6, md=2, title="Orders are large enough that buying and selling cost at most 1%."),
                    dbc.Col(dbc.Switch(id="portfolio-whole-shares", label="Whole shares only", value=False,
                                       **_saved()), width=6, md=2, className="align-self-end"),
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
                            _field("Balance", _trade_number("portfolio-cash-amount"), width=5, md=3),
                            _field("Currency", dcc.Dropdown(
                                id="portfolio-cash-currency", options=list(CURRENCIES), value="EUR", clearable=False,
                            ), width=4, md=2),
                            dbc.Col(dbc.Button("Save", id="portfolio-cash-save", color="secondary", size="sm",
                                               outline=True), width=3, md=2, className="align-self-end"),
                        ], className="g-2"),
                        html.Div(id="portfolio-cash-error", className="mt-2"),
                        html.Div(id="portfolio-cash", className="mt-2"),
                        html.Small("Trades recorded later are taken into account, but do not change these "
                                   "balances. Save a balance again once it includes them. Enter 0 to remove one.",
                                   className="text-muted"),
                    ])), width=12, lg=6),
            ]),
            _card("history", "Trades",
                  html.Div(id="portfolio-trades", className="table-responsive load-area",
                           style={"maxHeight": "420px"}),
                  html.Div(dbc.Button(icon_text("calendar", "Set dates"), id="portfolio-dates-open",
                                      color="secondary", size="sm", outline=True,
                                      title="Change the dates of all trades in one list"),
                           className="card-tools")),
        ], fluid=True),
    ])
