"""
Card of the Simulations tab: what following the suggestions would have done to your portfolio
"""
import base64
import csv
import io
from statistics import median

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import Input, Output, State, dcc, html, no_update
from dash.exceptions import PreventUpdate

from src.gui.components import metric_card
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import icon_text
from src.gui.utils.plot_theme import ACCENT, OVERVIEW_CONFIG, apply_dark_theme
from src.gui.utils.price_format import format_money, gain_class
from src.gui.utils.tables import hide_on_phones
from src.gui.utils.ticks import tab_opened
from src.services.market_data import serve_stale
from src.services.portfolio_advice import Limits, OrderRules
from src.services.portfolio_ledger import CURRENCIES
from src.services.portfolio_simulation import (
    SimulationInputError,
    SimulationResult,
    SimulationSettings,
    simulate,
)
from src.services.portfolio_valuation import load_portfolio
from src.utils.spreadsheet import spreadsheet_text

_PERIODS = {"first": "Since the first prediction", "30": "1 month", "91": "3 months", "182": "6 months",
            "365": "1 year", "730": "2 years"}
_INTERVALS = {1: "Every weekday", 5: "Every week", 10: "Every 2 weeks", 20: "Every 4 weeks"}

# Order of the parameters of read_settings()
_INPUTS = ("source", "amount", "cash", "monthly", "base", "period", "every", "trades", "limit-position", "limit-sector",
           "limit-risk", "fee", "spread", "tax", "stop", "target", "whole")

# Fewer days or trades say more about luck than about the signals
MIN_DAYS = 90
MIN_TRADES = 30
MAX_TRADES_SHOWN = 200


def _field(label: str, component, title: str | None = None, md: int = 2) -> dbc.Col:
    return dbc.Col([html.Label(label, className="field-label", title=title, htmlFor=component.id), component],
                   width=6, md=md)


def _number(name: str, value=None, **props) -> dcc.Input:
    return dcc.Input(id=f"portfolio-sim-{name}", type="number", value=value, **{"min": 0, "step": "any", **props},
                     persistence=True, persistence_type="local", className="form-control form-control-sm w-100")


def _choice(name: str, options, value) -> dcc.Dropdown:
    return dcc.Dropdown(id=f"portfolio-sim-{name}", options=options, value=value, clearable=False,
                        searchable=False, persistence=True, persistence_type="local")


def _options(labels: dict) -> list[dict]:
    return [{"value": value, "label": label} for value, label in labels.items()]


def create_card() -> dbc.Card:
    return dbc.Card([
        dbc.CardHeader([
            html.H5(icon_text("briefcase", "Portfolio Simulation")),
            html.Div(dbc.Button("Simulate", id="portfolio-sim-run", color="primary", size="sm"),
                     className="card-tools"),
        ]),
        dbc.CardBody([
            html.P("Replays the past with real prices and the predictions stored at the time: what would your "
                   "portfolio be worth if you had followed the suggestions of the Portfolio tab?",
                   className="text-muted small mb-2"),
            dbc.Row([
                _field("Start with", _choice("source", _options(
                    {"portfolio": "My portfolio today", "then": "My portfolio back then", "cash": "Money only"}),
                    "portfolio"),
                    "What you hold today, what you held at the start according to your trades, or an amount "
                    "without any holdings. The recorded cash is always today's"),
                _field("Total amount", _number("amount", placeholder="As it is"),
                       "Your portfolio is scaled to this total. Empty: its real size. Required for money only"),
                _field("Additional cash", _number("cash", placeholder="0"),
                       "Money to invest on top of the total amount"),
                _field("Paid in per month", _number("monthly", placeholder="0"),
                       "On the first day of every month. Without trades it stays cash; the MSCI World line invests it"),
                _field("Currency", _choice("base", list(CURRENCIES), "EUR")),
                _field("Period", _choice("period", _options(_PERIODS), "first")),
                _field("Decide", _choice("every", _options(_INTERVALS), 5)),
            ], className="g-2"),
            html.Details([html.Summary("More settings: limits, costs, tax, stop loss", className="small mt-2"), dbc.Row([
                _field("Trades", _choice("trades", _options(
                    {"all": "Buy and sell", "buy": "Only buy"}), "all"),
                    "Stop loss and take profit sell in both cases"),
                _field("Limit per stock (%)", _number("limit-position", 10, min=1, max=100)),
                _field("Limit per sector (%)", _number("limit-sector", 30, min=1, max=100)),
                _field("Risk per stock (%)", _number("limit-risk", 1, min=0.1, max=100),
                       "What a stock may cost in a usual bad month, as a share of the portfolio"),
                _field("Fee per order", _number("fee", 1)),
                _field("Spread and slippage (%)", _number("spread", 0.1, max=10),
                       "How much worse than the opening price every order is executed"),
                _field("Tax on gains (%)", _number("tax", 26.375, max=100),
                       "Of gains since the start of the simulation, less losses. 26.375 is the German rate "
                       "without church tax; allowances are not considered"),
                _field("Stop loss (%)", _number("stop", placeholder="None", max=100),
                       "Sell a position this far below its purchase price, or its price at the start"),
                _field("Take profit (%)", _number("target", placeholder="None"),
                       "Sell a position this far above its purchase price, or its price at the start"),
                dbc.Col(dbc.Switch(id="portfolio-sim-whole", label="Whole shares only", value=False,
                                   persistence=True, persistence_type="local"),
                        width=6, md=2, className="align-self-end"),
            ], className="g-2 mt-1")]),
        ], className="filter-bar"),
        dcc.Interval(id="portfolio-sim-clock", interval=1000, disabled=True),
        dbc.CardBody([
            html.Div(id="portfolio-sim-progress", className="text-muted small", style={"display": "none"}),
            html.Div(id="portfolio-sim-result"),
        ], className="py-2"),
    ], className="mb-3")


def create_capital_switch() -> html.Div:
    """Fills the capital that the amounts of the single simulations are calculated with."""
    return html.Div([
        dbc.Switch(id="portfolio-sim-own-capital", label="Use my portfolio", value=False,
                   persistence=True, persistence_type="local", className="mt-1"),
        html.Small(id="portfolio-sim-capital-note", className="text-muted"),
    ])


def own_capital(currency: str) -> tuple[float | None, str]:
    """Holdings and cash at current prices, and a note for the user."""
    portfolio = load_portfolio(currency)
    value = sum(h.value or 0.0 for h in portfolio.holdings) + portfolio.cash_value()
    if not value:
        return None, "Your portfolio is empty or has no prices. The entered amount is used."
    note = "Holdings and cash. Also shown in the details of a prediction and in their exported image."
    if unpriced := sorted({h.symbol for h in portfolio.holdings if h.value is None}):
        note = f"Without {', '.join(unpriced)}, which have no price. " + note
    return round(value, 2), note


def read_settings(source, amount, cash, monthly, base, period, every, trades, position, sector, risk,
                  fee, spread, tax, stop, target, whole) -> SimulationSettings:
    """Settings from the inputs, in the order of the card. An emptied limit gets its default."""
    def share(percent, default: float) -> float:
        return min(max(percent or default, 0.1), 100) / 100

    return SimulationSettings(
        base=base, days=None if period == "first" else int(period), own_portfolio=source != "cash",
        as_held_then=source == "then",
        amount=amount or None, extra_cash=cash or 0.0, monthly=monthly or 0.0, buy_only=trades == "buy", every=int(every),
        limits=Limits(share(position, 10), share(sector, 30), share(risk, 1)),
        rules=OrderRules(fee or 0.0, bool(whole)), cost_pct=spread or 0.0, tax_pct=tax or 0.0,
        stop_loss_pct=stop or None, take_profit_pct=target or None,
    )


def _result_metrics(result: SimulationResult) -> html.Div:
    base, history = result.settings.base, result.history
    paid = history["paid"].iloc[-1]

    def line(icon_name: str, title: str, name: str):
        change = result.gain_pct(name)
        if change is None:
            return metric_card(icon_name, title, "N/A", meta_left="No prices for this period")
        end = history[name].iloc[-1]
        return metric_card(icon_name, title, format_money(end, base), gain_class(end - paid),
                           meta_left=f"{change:+.1f}% ({format_money(end - paid, base, signed=True)})",
                           meta_right=f"Largest drop {result.drawdown_pct(name):.1f}%")

    return html.Div([
        line("flask-conical", "Simulated", "simulated"),
        line("briefcase", "Nothing traded", "hold"),
        line("activity", "All in MSCI World", "benchmark"),
        metric_card("coins", "Costs and taxes", format_money(result.fees + result.spread + result.taxes, base),
                    meta_left=f"Costs {format_money(result.fees + result.spread, base)}",
                    meta_right=f"Taxes {format_money(result.taxes, base)}"),
        metric_card("wallet", "Cash at the end", format_money(result.cash, base),
                    meta_left=f"{len(result.trades)} trades", meta_right=f"{len(result.positions)} positions"),
    ], className="metric-grid metric-grid-5 mb-3")


def _figure(result: SimulationResult) -> go.Figure:
    history, base = result.history, result.settings.base
    fig = go.Figure()
    if result.settings.monthly:
        fig.add_scatter(x=history.index, y=history["paid"], name="Paid in",
                        line={"color": "#657a86", "width": 1.5, "dash": "dot"})
    for column, name, color, width in (("hold", "Nothing traded", "#8ea1ac", 1.5),
                                       ("benchmark", "All in MSCI World", "#e5b04a", 1.5),
                                       ("simulated", "Simulated", ACCENT, 2)):
        if history[column].notna().any():
            fig.add_scatter(x=history.index, y=history[column], name=name, line={"color": color, "width": width})
    fig.update_traces(hovertemplate=f"%{{y:,.2f}} {base}")
    return apply_dark_theme(fig, hovermode="x unified", legend={"orientation": "h", "y": 1.02, "yanchor": "bottom"},
                            yaxis={"tickformat": ",.0f", "ticksuffix": f" {base}"},
                            margin={"l": 80, "r": 20, "t": 16, "b": 40})


def _luck(result: SimulationResult) -> dbc.Alert | None:
    """Whether the signals did better than the same signals given to the wrong securities."""
    beaten = result.beaten_share()
    if beaten is None:
        return None
    runs, middle = len(result.random_gains), median(result.random_gains)
    verdict, color = (
        ("The news signals probably helped.", "success") if beaten >= 0.95 else
        ("The news signals probably did harm.", "danger") if beaten <= 0.05 else
        ("This is within what luck alone can do.", "secondary"))
    return dbc.Alert([
        html.Strong(f"Skill or luck? {verdict} "),
        f"The simulation made {result.gain_pct():+.1f}% and beat {beaten:.0%} of {runs} runs in which the same signals "
        f"were dealt to random securities. Those made {middle:+.1f}% in the middle, from "
        f"{result.random_gains[0]:+.1f}% to {result.random_gains[-1]:+.1f}%.",
    ], color=color, className="py-2")


def _notes(result: SimulationResult) -> list:
    """What to keep in mind when reading the result."""
    days = (result.history.index[-1] - result.history.index[0]).days
    warnings = []
    if not result.predictions:
        warnings.append("There are no predictions for this period, so nothing was bought or sold on news.")
    elif result.first_prediction and result.first_prediction.date() > result.history.index[1].date():
        warnings.append(f"The first prediction is from {result.first_prediction:%Y-%m-%d}. "
                        "Before that day there were no signals to follow.")
    if days < MIN_DAYS or len(result.trades) < MIN_TRADES:
        warnings.append(f"{days} days with {len(result.trades)} trades are too few to tell skill from luck.")
    if result.missing:
        warnings.append("Left out everywhere, because there are no prices for the start: "
                        + ", ".join(result.missing) + ".")
    if result.unpriced:
        warnings.append(f"{result.unpriced} securities with good news have no prices and were not bought. If these "
                        "are many, the price provider may be refusing requests; try again later.")
    if result.not_traded:
        warnings.append(f"{result.not_traded} orders were dropped because the exchange stayed closed.")
    held = ("It starts with what you hold today, not with what you held then; the comparison without trades "
            "does the same. " if result.settings.own_portfolio and not result.settings.as_held_then else
            "It starts with what you held then and ignores your own later trades. The cash is today's. "
            if result.settings.as_held_then else "")
    return [
        dbc.Alert([html.Div(text) for text in warnings], color="warning", className="py-2") if warnings else None,
        html.P(f"{held}Orders are executed at the next opening price after the decision. Prices include dividends. "
               "Taxes on gains not yet realized are not deducted from any line. Securities that are no longer "
               "listed have no prices and are never bought, which makes the result look slightly better. "
               "The Portfolio tab suggests no amounts while the predictions are no better than a coin toss or buying everything; "
               "the simulation trades anyway.", className="text-muted small"),
    ]


def _trades_table(result: SimulationResult):
    if not result.trades:
        return html.P("No trades. The signals were too weak, or there was no money to invest.", className="text-muted")
    base = result.settings.base
    rows = [html.Tr([
        html.Td(f"{trade.day:%Y-%m-%d}", className="text-nowrap"),
        html.Td(company_label(trade.symbol, result.names.get(trade.symbol)), className="cell-name"),
        html.Td(dbc.Badge(trade.kind.upper(), color="success" if trade.kind == "buy" else "danger")),
        html.Td(trade.reason),
        html.Td(f"{trade.quantity:,.4f}".rstrip("0").rstrip("."), className="cell-number"),
        html.Td(format_money(trade.price, base), className="cell-number"),
        html.Td(format_money(trade.amount, base), className="cell-number"),
        html.Td("" if trade.gain is None else format_money(trade.gain, base, signed=True),
                className=f"{gain_class(trade.gain)} cell-number"),
    ]) for trade in reversed(result.trades[-MAX_TRADES_SHOWN:])]
    numeric = {"Quantity", "Price", "Amount", "Gain"}
    table = dbc.Table([
        html.Thead(html.Tr([html.Th(text, className="cell-number" if text in numeric else None)
                            for text in ("Date", "Security", "Trade", "Reason", "Quantity", "Price",
                                         "Amount", "Gain")])),
        html.Tbody(rows),
    ], hover=True)
    return hide_on_phones(table, "Reason", "Quantity", "Price")


def _positions_table(result: SimulationResult):
    base, total = result.settings.base, result.history["simulated"].iloc[-1]
    return dbc.Table([
        html.Thead(html.Tr([html.Th("Security"), html.Th("Value", className="cell-number"),
                            html.Th("Share", className="cell-number")])),
        html.Tbody([html.Tr([
            html.Td(company_label(symbol, result.names.get(symbol)), className="cell-name"),
            html.Td(format_money(value, base), className="cell-number"),
            html.Td(f"{value / total * 100:.1f}%", className="cell-number"),
        ]) for symbol, value in result.positions.items()]),
    ], hover=True)


def _variants_table(result: SimulationResult) -> html.Div:
    base = result.settings.base
    rows = [("Your settings", result.gain_pct(), result.drawdown_pct(), len(result.trades),
             result.fees + result.spread + result.taxes)]
    rows += [(v.label, v.gain_pct, v.drawdown_pct, v.trades, v.costs) for v in result.variants]
    return html.Div([
        html.P("The same period with one setting changed. The best row is best in hindsight: a small lead "
               "says nothing about the future.", className="text-muted small mt-2 mb-1"),
        hide_on_phones(dbc.Table([
            html.Thead(html.Tr([html.Th("Setting"), *(html.Th(text, className="cell-number") for text in (
                "Gain", "Largest drop", "Trades", "Costs and taxes"))])),
            html.Tbody([html.Tr([
                html.Td(html.Strong(label) if not index else label),
                html.Td(f"{gain:+.1f}%", className=f"{gain_class(gain)} cell-number"),
                html.Td(f"{drop:.1f}%", className="cell-number"),
                html.Td(f"{trades}", className="cell-number"),
                html.Td(format_money(costs, base), className="cell-number"),
            ]) for index, (label, gain, drop, trades, costs) in enumerate(rows)]),
        ], hover=True), "Trades"),
    ])


def trades_csv(result: SimulationResult) -> str:
    """All simulated trades, for a spreadsheet."""
    file = io.StringIO()
    writer = csv.writer(file)
    writer.writerow(("date", "symbol", "name", "trade", "reason", "quantity", "price", "amount", "fee",
                     "gain before tax", "currency"))
    for t in result.trades:
        name = spreadsheet_text(result.names.get(t.symbol, ""))
        writer.writerow((t.day, spreadsheet_text(t.symbol), name, t.kind, spreadsheet_text(t.reason),
                         f"{t.quantity:.6f}", f"{t.price:.4f}",
                         f"{t.amount:.2f}", f"{t.fee:.2f}", "" if t.gain is None else f"{t.gain:.2f}",
                         result.settings.base))
    return file.getvalue()


def _gains_table(result: SimulationResult):
    base = result.settings.base
    return dbc.Table([
        html.Thead(html.Tr([html.Th("Security"), html.Th("Gain before tax", className="cell-number")])),
        html.Tbody([html.Tr([
            html.Td(company_label(symbol, result.names.get(symbol)), className="cell-name"),
            html.Td(format_money(gain, base, signed=True), className=f"{gain_class(gain)} cell-number"),
        ]) for symbol, gain in result.gains.items()]),
    ], hover=True)


def _details(title: str, body) -> html.Details:
    return html.Details([
        html.Summary(title, className="create-sim-summary"),
        html.Div(body, className="table-responsive", style={"maxHeight": "420px", "overflowY": "auto"}),
    ], className="create-sim-details")


def render_result(result: SimulationResult) -> html.Div:
    shown = min(len(result.trades), MAX_TRADES_SHOWN)
    count = f"{len(result.trades)}" if shown == len(result.trades) else f"latest {shown} of {len(result.trades)}"
    return html.Div([
        _result_metrics(result),
        dcc.Graph(figure=_figure(result), config=OVERVIEW_CONFIG, style={"height": "320px"}),
        _luck(result),
        *_notes(result),
        _details("Other settings", _variants_table(result)) if result.variants else None,
        _details("Gain by security", _gains_table(result)),
        _details(f"Trades ({count})", _trades_table(result)),
        _details(f"Positions at the end ({len(result.positions)})", _positions_table(result)),
        # Made in the browser from the page itself, so no copy is kept on the server
        html.A(icon_text("download", "Trades as CSV"), download="simulated_trades.csv",
               href="data:text/csv;charset=utf-8;base64,"
                    + base64.b64encode(trades_csv(result).encode()).decode(),
               className="btn btn-outline-secondary btn-sm mt-2") if result.trades else None,
    ])


# Of the running simulation; the dashboard has one user
_progress = {"done": 0, "total": 0}


def progress_text(done: int, total: int) -> str:
    if not total:
        return "Reading the predictions..."
    if done < total:
        return f"Loading prices: {done} of {total} securities. They are kept for an hour."
    return "Calculating, and repeating it with random signals..."


def register_callbacks(app):
    # Also runs when the page loads: the details of a prediction need the amount on other tabs
    @app.callback(
        [Output("portfolio-capital-input", "value"), Output("portfolio-capital-input", "disabled"),
         Output("portfolio-sim-capital-note", "children")],
        [Input("portfolio-sim-own-capital", "value"), Input("portfolio-currency-dropdown", "value"),
         tab_opened("simulations")],
    )
    @safe_callback(
        default_return=(no_update, False, "Your portfolio could not be read. The entered amount is used."),
        log_traceback=False,
    )
    @serve_stale()
    def fill_capital(own, currency, _opened):
        if not own:
            return no_update, False, ""
        value, note = own_capital(currency or "USD")
        return (no_update, False, note) if value is None else (value, True, note)

    @app.callback(Output("portfolio-sim-progress", "children"), Input("portfolio-sim-clock", "n_intervals"),
                  prevent_initial_call=True)
    def show_progress(_ticks):
        return progress_text(**_progress)

    @app.callback(
        Output("portfolio-sim-result", "children"),
        Input("portfolio-sim-run", "n_clicks"),
        [State(f"portfolio-sim-{name}", "value") for name in _INPUTS],
        running=[(Output("portfolio-sim-run", "disabled"), True, False),
                 (Output("portfolio-sim-run", "children"), "Simulating...", "Simulate"),
                 (Output("portfolio-sim-clock", "disabled"), False, True),
                 (Output("portfolio-sim-progress", "style"), {}, {"display": "none"}),
                 (Output("portfolio-sim-progress", "children"), progress_text(0, 0), ""),
                 # The previous result does not belong to the new settings
                 (Output("portfolio-sim-result", "style"), {"opacity": 0.4}, {})],
        prevent_initial_call=True,
    )
    @safe_callback(
        default_return=dbc.Alert("The portfolio could not be simulated.", color="danger"),
        log_traceback=False,
    )
    def run_simulation(clicks, *values):
        if not clicks:
            raise PreventUpdate
        _progress.update(done=0, total=0)
        try:
            return render_result(simulate(
                read_settings(*values), report=lambda done, total: _progress.update(done=done, total=total)))
        except SimulationInputError as error:
            return dbc.Alert(str(error), color="info")
