"""Strategies against news: a page inside the Simulations tab.

The work is done by ``scripts/backtest.py strategies`` in a process of its own, see
``src/services/backtest_jobs.py``.
"""
from datetime import datetime

import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html, no_update
from dash.exceptions import PreventUpdate

from src.gui.tabs.backtest import render_job
from src.gui.utils.icons import icon_text
from src.gui.utils.options import HORIZON_FILTER_OPTIONS
from src.gui.utils.price_format import gain_class
from src.gui.utils.strategy_style import percent, result_range, verdict_badge
from src.gui.utils.tables import hide_on_phones
from src.gui.utils.time_format import local_time
from src.services import backtest_jobs as jobs
from src.strategies.catalog import load_strategies, testable
from src.strategies.comparison import VOTE

SUBTAB_ID = "sim-tab-strategies"
POLL_MS = 2000


def create_layout() -> html.Div:
    strategies = load_strategies()
    return html.Div([
        dcc.Store(id="strategy-job"),
        dcc.Interval(id="strategy-poll", interval=POLL_MS, disabled=True),
        dbc.Card([
            dbc.CardHeader(html.H5("Do strategies and news do better together?")),
            dbc.CardBody([
                html.P("Tests each strategy on its own over ten years, then compares it with the trades from past "
                       "news: news alone, the strategy alone, and only the trades on which both agree. The news come "
                       "from the Backtest page; the live data is never changed.", className="text-muted small"),
                dbc.Row([
                    dbc.Col([
                        html.Label("Strategies (empty: all that can be tested)", htmlFor="strategy-chosen",
                                   className="field-label"),
                        dcc.Dropdown(id="strategy-chosen", multi=True, placeholder="All strategies", options=[
                            {"label": strategies[name].name, "value": name} for name in testable()]),
                    ], width=12, lg=True),
                    dbc.Col([
                        html.Label("Holding time of the news trades", htmlFor="strategy-horizon",
                                   className="field-label"),
                        dcc.Dropdown(id="strategy-horizon", options=HORIZON_FILTER_OPTIONS[1:], value="5d",
                                     clearable=False, style={"minWidth": "9rem"}),
                    ], width="auto"),
                    dbc.Col(dbc.Button(icon_text("play", "Compare"), id="strategy-run", color="primary", size="sm",
                                       n_clicks=0), width="auto"),
                ], className="g-3 align-items-end"),
                html.Div(id="strategy-message", className="mt-2"),
                html.Div(id="strategy-progress"),
            ]),
        ], className="mb-3"),
        dbc.Card([
            dbc.CardHeader([
                html.H5("Result"),
                html.Div(dcc.Dropdown(id="strategy-history", placeholder="No comparison yet", clearable=False,
                                      style={"minWidth": "min(24rem, 70vw)"}), className="card-tools"),
            ]),
            dbc.CardBody(html.Div("Start a comparison to see what the strategies add to the news.",
                                  id="strategy-result", className="text-muted")),
        ]),
    ])


def _name(strategy_id: str) -> str:
    if strategy_id == VOTE:
        return "Majority of these strategies"
    strategy = load_strategies().get(strategy_id)
    return strategy.name if strategy else strategy_id


def _card_cell(card: dict) -> html.Td:
    if not card["trades"]:
        return html.Td("\u2014", className="text-muted")
    return html.Td([
        html.Div(percent(card["net_bps"]), className=gain_class(card["net_bps"], digits=0)),
        html.Small(f"{card['trades']:,} trades, {card['hit_rate']:.0%} right", className="text-muted"),
    ])


def _table(headers: list[str], rows: list[html.Tr], *secondary: str) -> html.Div:
    table = dbc.Table([html.Thead(html.Tr([html.Th(text) for text in headers])), html.Tbody(rows)],
                      size="sm", hover=True, className="mb-0")
    return html.Div(hide_on_phones(table, *secondary), className="table-responsive")


def conclusion(news: dict) -> str:
    """The answer in one or two sentences."""
    rows = news["rows"]
    better = [_name(name) for name, row in rows.items() if row["verdict"] == "better"]
    judged = sum(row["verdict"] != "too little data" for row in rows.values())
    if not judged:
        return ("There are too few trades on which news and strategy agree for an answer. Collect more past news on "
                "the Backtest page.")
    if better:
        return (f"The news trades did better where these strategies agreed: {', '.join(better)}. Check it again on "
                "newer news before you rely on it.")
    return (f"None of the {judged} strategies with enough trades made the news trades clearly better.")


def render_news(result: dict) -> html.Div:
    news = result["news"]
    if "reason" in news:
        return dbc.Alert(["The comparison with the news was not possible: ", news["reason"],
                          ". Collect, analyse and price past news on the Backtest page first."],
                         color="warning", className="py-2")
    base = news["news"]
    rows = [html.Tr([
        html.Td(_name(name)), _card_cell(row["alone"]), _card_cell(row["together"]),
        html.Td([html.Div(percent(row["difference_bps"]), className=gain_class(row["difference_bps"], digits=0)),
                 html.Small(f"{percent(row['difference_low'])} to {percent(row['difference_high'])}",
                            className="text-muted")]) if "difference_bps" in row else html.Td("\u2014"),
        html.Td(verdict_badge(row["verdict"])),
    ]) for name, row in sorted(news["rows"].items(), key=lambda item: -item[1].get("difference_low", -1e9))]
    return html.Div([
        html.P(conclusion(news), className="mb-2"),
        html.Div([
            html.Span("News alone: "),
            html.Strong(percent(base["net_bps"]), className=gain_class(base["net_bps"], digits=0)),
            html.Span(f" per trade, {base['trades']:,} trades of {news['companies']} companies, {news['from']} to "
                      f"{news['to']}, held for {result['horizon']}"),
        ], className="mb-2"),
        _table(["Strategy", "Strategy alone", "News and strategy", "Against the other news trades", "Verdict"], rows,
               "Strategy alone"),
    ])


def render_alone(result: dict) -> html.Div:
    alone = result["alone"]
    rows = [html.Tr([
        html.Td([_name(name), html.Div(html.Small("S&P 500 fund" if card["market"] else "Stocks", className="text-muted"))]),
        _card_cell(card), html.Td(result_range(card)), html.Td(f"{card['hold']} sessions" if card["hold"] > 1 else "1 session"),
        html.Td(verdict_badge(card["verdict"])),
    ]) for name, card in sorted(alone["rows"].items(), key=lambda item: -item[1].get("net_bps_low", -1e9))]
    return html.Div([
        html.P(f"{alone['stocks']} large US stocks, {alone['from']} to {alone['to']}. Calendar effects trade the S&P 500 "
               "fund over its whole history.", className="text-muted small mb-2"),
        _table(["Strategy", "Per trade", "Likely range", "Held for", "Verdict"], rows, "Likely range", "Held for"),
    ])


def render_result(result: dict) -> html.Div:
    return html.Div([
        html.H6("With the news"), render_news(result),
        html.H6("On their own, over years", className="mt-4"), render_alone(result),
        html.P(["All returns are per trade, after costs of "
                f"{result['cost_bps'] / 100:.2f}%, beyond what the market or the average of the same stocks earned. The "
                "ranges allow for the number of strategies tried. Entries follow the usual rules, but every position is "
                "sold after a fixed time, without stops. The stocks are today's large ones; failed companies are "
                "missing. Past results say little about the future."], className="text-muted small mt-3 mb-0"),
    ])


def _history_option(job: dict) -> dict:
    result = job["result"]
    number = len(result["strategies"])
    what = _name(result["strategies"][0]) if number == 1 else f"{number} strategies"
    when = local_time(datetime.fromisoformat(job["started"]))
    return {"label": f"{when:%Y-%m-%d %H:%M}, {what}, {result['horizon']}", "value": job["id"]}


def register_callbacks(app) -> None:
    @app.callback(
        Output("strategy-message", "children"), Output("strategy-job", "data"),
        Input("strategy-run", "n_clicks"),
        State("strategy-chosen", "value"), State("strategy-horizon", "value"),
        prevent_initial_call=True,
    )
    def start_comparison(clicks, chosen, horizon):
        if not clicks:
            raise PreventUpdate
        try:
            return None, jobs.start("strategies", horizon=horizon, only=chosen or None)["id"]
        except jobs.JobError as error:
            return dbc.Alert(f"Not started: {error}.", color="warning", className="py-2"), no_update

    @app.callback(
        Output("strategy-progress", "children"), Output("strategy-poll", "disabled"),
        Output("strategy-history", "options"), Output("strategy-history", "value"),
        Input("strategy-poll", "n_intervals"), Input("strategy-job", "data"), Input("bt-stopped", "data"),
        Input("sim-subtabs", "active_tab"),
        State("strategy-history", "options"),
        prevent_initial_call=True,
    )
    def follow_job(_ticks, _started, _stopped, subtab, options):
        if subtab != SUBTAB_ID:
            raise PreventUpdate
        job = jobs.latest(jobs.STRATEGIES)
        history = [_history_option(done) for done in jobs.finished_tests(kind=jobs.STRATEGIES)]
        known = {option["value"] for option in options or []}
        newest = history[0]["value"] if history else None
        if newest is None or newest in known:
            history, newest = no_update, no_update  # keep the result the user looks at
        return render_job(job), not (job and job["state"] == "running"), history, newest

    @app.callback(
        Output("strategy-result", "children"), Output("strategy-result", "className"),
        Input("strategy-history", "value"), prevent_initial_call=True,
    )
    def show_result(job_id):
        job = jobs.get(job_id)
        if not job or job["kind"] != jobs.STRATEGIES or job["state"] != "done":
            raise PreventUpdate
        return render_result(job["result"]), ""
