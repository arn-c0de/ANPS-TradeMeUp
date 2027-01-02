"""Backtest: test and tune the algorithms on past news. A page inside the Simulations tab.

The work is done by ``scripts/backtest.py`` in processes of their own, see
``src/services/backtest_jobs.py``. Nothing here reads or changes the live data.
"""
import logging
from datetime import UTC, date, datetime, timedelta

import dash
import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import ALL, Input, Output, State, dcc, html
from dash.exceptions import PreventUpdate

from src.gui.utils.date_filter import date_range_picker
from src.gui.utils.event_names import event_name
from src.gui.utils.icons import icon_text
from src.gui.utils.options import HORIZON_FILTER_OPTIONS
from src.gui.utils.plot_theme import DOWN, OVERVIEW_CONFIG, UP, apply_dark_theme
from src.gui.utils.price_format import gain_class
from src.gui.utils.tables import hide_on_phones
from src.gui.utils.time_format import format_duration, local_time
from src.services import backtest_jobs as jobs
from src.services.backtest import (
    DEFAULT_HOLDOUT_DAYS,
    MIN_DAYS,
    MIN_TRADES,
    PARAMETERS,
    days_needed,
    default_parameters,
)

logger = logging.getLogger(__name__)

SUBTAB_ID = "sim-tab-backtest"
POLL_MS = 2000
TOKENS_PER_ARTICLE = 2_500
DEFAULT_TOKENS = 500_000

_COMMAND_NAMES = {"fetch": "Fetch headlines", "import": "Copy from live database", "analyze": "Analysis",
                  "prices": "Load prices", "run": "Test", "tune": "Comparison", "verify": "Final check",
                  "strategies": "Comparison of strategies", "signals": "Check of the signals",
                  "portfolios": "ETF comparison"}
_PARAMETER_NAMES = {
    "threshold": "Impact threshold", "min_confidence": "Minimum confidence",
    "sentiment_tilt": "Weight of sentiment", "surprise_tilt": "Weight of surprise",
    "move_per_impact": "Expected move per impact",
}
_GROUP_NAMES = {"weight": "Impact weight", "exposure": "Exposure", "severity": "Event severity"}
_VERDICT_COLORS = {"better than the market": "success", "better": "success",
                   "worse than the market": "danger", "worse": "danger", "too little data": "warning"}


def _parameter_name(name: str) -> str:
    group, _, key = name.partition(".")
    return f"{_GROUP_NAMES[group]}: {key.replace('_', ' ')}" if key else _PARAMETER_NAMES.get(name, name)


def _button(icon_name: str, label: str, button_id: str, *, color: str = "primary", outline: bool = True,
            title: str = "") -> dbc.Button:
    return dbc.Button(icon_text(icon_name, label), id=button_id, color=color, outline=outline, size="sm",
                      title=title)


def _period(picker_id: str, label: str, start: date | None = None, end: date | None = None) -> html.Div:
    return html.Div([
        html.Label(label, htmlFor=picker_id, className="field-label"),
        date_range_picker(picker_id, start=start, end=end, persistence=True, persistence_type="session"),
    ])


def create_layout() -> html.Div:
    """The page; its content is loaded when it is opened."""
    today = datetime.now(UTC).date()
    return html.Div([
        dcc.Store(id="bt-data-started"),
        dcc.Store(id="bt-test-started"),
        dcc.Store(id="bt-stopped"),
        dcc.Store(id="bt-data-version"),
        dcc.Store(id="bt-preset"),
        dcc.Interval(id="bt-poll", interval=POLL_MS, disabled=True),
        dcc.ConfirmDialog(id="bt-confirm-analyze"),
        dcc.ConfirmDialog(id="bt-confirm-verify", message=(
            f"The final check looks at the newest {DEFAULT_HOLDOUT_DAYS} days, which no test sees. "
            "Use it once per idea: whoever tries until one passes only finds luck. Check now?")),
        _data_card(today),
        _test_card(),
        dbc.Card([
            dbc.CardHeader([
                html.H5(icon_text("chart-column", "Result")),
                html.Div(dcc.Dropdown(id="bt-history", placeholder="No test yet", clearable=False,
                                      style={"minWidth": "min(24rem, 70vw)"}), className="card-tools"),
            ]),
            dbc.CardBody(html.Div("Start a test to see how the predictions would have done.",
                                  id="bt-result", className="text-muted")),
        ]),
    ])


def _data_card(today: date) -> dbc.Card:
    return dbc.Card([
        dbc.CardHeader([
            html.H5(icon_text("database", "1. Past news")),
            html.Div(_button("refresh-cw", "Refresh", "bt-refresh", color="secondary"), className="card-tools"),
        ]),
        dbc.CardBody([
            html.P("Past news live in a database of their own. The live data is never changed.",
                   className="text-muted small mb-2"),
            dbc.Row([
                # The days before the holdout: the most recent ones that can be used for tuning
                dbc.Col(_period("bt-data-period", "Period", today - timedelta(days=2 * DEFAULT_HOLDOUT_DAYS),
                                today - timedelta(days=DEFAULT_HOLDOUT_DAYS + 1)), width="auto"),
                dbc.Col([
                    html.Label("Token budget", htmlFor="bt-max-tokens", className="field-label"),
                    dbc.Input(id="bt-max-tokens", type="number", value=DEFAULT_TOKENS, min=10_000,
                              max=jobs.MAX_TOKENS, step=10_000, size="sm", style={"width": "9rem"}),
                ], width="auto"),
            ], className="g-3 align-items-end mb-2"),
            html.Div([
                _button("download", "Fetch headlines", "bt-fetch",
                        title="Headlines of Reuters through Google News, free, about 15 seconds per day"),
                _button("database", "Copy from live database", "bt-import",
                        title="Copies articles and their analyses, free"),
                _button("brain", "Analyse (costs tokens)", "bt-analyze",
                        title="Analyses the open articles of the period, evenly over its days"),
                _button("chart-line", "Load prices", "bt-prices",
                        title="Daily prices of all companies found, free. Needed before a test"),
            ], className="card-tools mb-2"),
            html.Div(id="bt-data-message"),
            html.Div(id="bt-data-job"),
            html.Div(id="bt-data-overview", className="load-area mt-2"),
        ]),
    ], className="mb-3")


def _test_card() -> dbc.Card:
    live = default_parameters()
    return dbc.Card([
        dbc.CardHeader(html.H5(icon_text("flask-conical", "2. Test and compare"))),
        dbc.CardBody([
            dbc.Row([
                dbc.Col(_period("bt-test-period", "Period (empty: everything)"), width="auto"),
                dbc.Col([
                    html.Label("Horizon", htmlFor="bt-horizon", className="field-label"),
                    dcc.Dropdown(id="bt-horizon", options=HORIZON_FILTER_OPTIONS[1:], value="1d", clearable=False,
                                 style={"minWidth": "7rem"}),
                ], width="auto"),
                dbc.Col(dbc.Switch(id="bt-exact-time", value=False, label="Source-stamped articles only"),
                        width="auto", className="align-self-end mb-1"),
                dbc.Col([
                    html.Label("Parameters to change (empty: as in the live pipeline)",
                               htmlFor="bt-parameters", className="field-label"),
                    dcc.Dropdown(id="bt-parameters", multi=True, placeholder="Live parameters", options=[
                        {"label": f"{_parameter_name(name)} (live {live[name]:g})", "value": name}
                        for name in PARAMETERS]),
                ], width=12, lg=True),
            ], className="g-3 mb-2"),
            html.Div(id="bt-parameter-inputs"),
            html.Div([
                _button("play", "Test", "bt-run", outline=False,
                        title="How the predictions would have done with these values"),
                _button("sliders-horizontal", "Compare values", "bt-tune",
                        title="Tries every combination of the values, such as 0.3, 0.4, 0.5"),
                _button("shield-check", "Final check", "bt-verify", color="warning",
                        title="Compares the values with the live ones on the newest days"),
            ], className="card-tools mb-2"),
            html.Div(f"No test sees the newest {DEFAULT_HOLDOUT_DAYS} days; they are kept for the final check.",
                     className="text-muted small"),
            html.Div(id="bt-test-message", className="mt-2"),
            html.Div(id="bt-test-job"),
        ]),
    ], className="mb-3")


# --- rendering ----------------------------------------------------------------

def _percent(bps: float | None) -> str:
    """Basis points as a signed percentage."""
    return "\u2014" if bps is None else f"{bps / 100:+.2f}%".replace("-", "\u2212")


def _share(value: float | None) -> str:
    return "\u2014" if value is None else f"{value:.1%}"


def _gain(bps: float | None) -> html.Td:
    return html.Td(_percent(bps), className=gain_class(bps, digits=0))


def _table(headers: list[str], rows: list[html.Tr], *secondary: str) -> html.Div:
    table = dbc.Table([html.Thead(html.Tr([html.Th(header) for header in headers])), html.Tbody(rows)],
                      size="sm", hover=True, className="mb-0")
    return html.Div(hide_on_phones(table, *secondary), className="table-responsive")


def _verdict(text: str) -> dbc.Badge:
    return dbc.Badge(text, color=_VERDICT_COLORS.get(text, "secondary"))


def _values_text(parameters: dict) -> str:
    return ", ".join(f"{_parameter_name(name)} {value:g}" for name, value in parameters.items()) or "Live parameters"


def render_overview(status: dict) -> html.Div:
    """Articles per month and what is still to do."""
    rows = [html.Tr([html.Td(month, className="text-nowrap"), *(html.Td(f"{row[key]:,}") for key in ("articles", "analyzed", "with_entities")),
                     html.Td(f"{row['open']:,}")])
            for month, row in status["months"].items()]
    if not rows:
        return html.Div("No past news yet. Choose a period and fetch headlines.", className="text-muted")
    open_articles = sum(row["open"] for row in status["months"].values())
    notes = [f"Prices of {status['priced_tickers']} companies and funds"
             + (f" until {status['prices_until']}" if status["prices_until"] else ""),
             f"final check from {status['holdout_from']}, used {status['holdout_checks']} times"]
    if open_articles:
        notes.append(f"analysing all open articles costs about {open_articles * TOKENS_PER_ARTICLE / 1e6:.1f} "
                     "million tokens")
    missing = status.get("tickers_without_prices")
    return html.Div([
        _table(["Month", "Articles", "Analysed", "With company", "Open"], rows, "With company"),
        html.Div("; ".join(notes) + ".", className="text-muted small mt-2"),
        html.Div(icon_text("triangle-alert", f"{missing} companies or funds have no prices yet and are left out of "
                                             "tests. Load prices."),
                 className="text-warning small mt-1") if missing else None,
    ])


def render_job(job: dict | None) -> html.Div | None:
    """State of a job. Tests show their outcome in the result card instead."""
    if job is None:
        return None
    name = _COMMAND_NAMES[job["command"]]
    started = datetime.fromisoformat(job["started"])
    if job["state"] == "running":
        elapsed = format_duration(datetime.now(UTC) - started)
        if job["kind"] == jobs.TEST and (waiting := jobs.waiting()):
            elapsed += f", {waiting} more to repeat"
        share = job.get("share")
        return html.Div([
            html.Div([
                html.Span(icon_text("loader-circle", f"{name} is running, {elapsed}")),
                dbc.Button(icon_text("square", "Stop"), id={"type": "bt-stop", "index": job["kind"]},
                           color="danger", outline=True, size="sm"),
            ], className="card-tools"),
            dbc.Progress(value=100 if share is None else round(share * 100), striped=True, animated=True,
                         label=None if share is None else f"{share:.0%}", className="my-2"),
            html.Div(job.get("progress", "Starting..."), className="text-muted small"),
        ], className="my-2")
    when = f"{local_time(started):%Y-%m-%d %H:%M}"
    if job["state"] == "failed":
        return dbc.Alert(f"{name} of {when} failed: {job['error']}", color="danger", className="my-2 py-2")
    if job["state"] in ("stopped", "interrupted"):
        return dbc.Alert(f"{name} of {when} was {job['state']}. What it had stored is kept; start it again to "
                         "continue.", color="warning", className="my-2 py-2")
    if job["kind"] != jobs.DATA:
        return None
    return dbc.Alert(f"{name} of {when} is done. {_data_result(job['command'], job['result'])}",
                     color="success", className="my-2 py-2")


def _data_result(command: str, result: dict) -> str:
    if command == "fetch":
        return f"{result['saved']:,} new articles. Next: analyse them."
    if command == "import":
        return f"{result['copied'].get('raw_news', 0):,} new articles. Next: load prices."
    if command == "analyze":
        return (f"{result['analyzed']:,} articles for {result['tokens']:,} tokens, {result['open']:,} are still "
                "open. Next: load prices.")
    missing = result["missing"]
    return (f"{result['downloaded']} loaded, {result['already_current']} were up to date"
            + (f", none found for {len(missing)}: {', '.join(missing[:8])}{'...' if len(missing) > 8 else ''}."
               if missing else "."))


def _card_cells(card: dict) -> list[html.Td]:
    """Trades, days, hits, always up, net and range of a scorecard."""
    if not card["trades"]:
        return [html.Td("0"), html.Td("0"), *(html.Td("\u2014") for _ in range(4))]
    return [html.Td(f"{card['trades']:,}"), html.Td(card["days"]), html.Td(_share(card["hit_rate"])),
            html.Td(_share(card["always_up"])), _gain(card["net_bps"]),
            html.Td(f"{_percent(card['net_bps_low'])} to {_percent(card['net_bps_high'])}")]


_CARD_HEADERS = ["Predictions", "Days", "Right", "Always up", "Per prediction", "Range (95%)"]
_EXPLANATION = (
    "Per prediction: average return beyond the S&P 500 and after costs. Always up: how often simply buying "
    "the same securities was right. If the range includes zero, the result can be luck. "
    f"A verdict needs {MIN_TRADES} predictions on {MIN_DAYS} days, over 20 sessions on {days_needed('20d')}: "
    "neighbouring days share most of their sessions.")


def _day_figure(days: list[dict]) -> go.Figure:
    values = [day["net_bps"] / 100 for day in days]
    figure = go.Figure(go.Bar(
        x=[day["day"] for day in days], y=values, marker_color=[UP if value >= 0 else DOWN for value in values],
        customdata=[day["trades"] for day in days],
        hovertemplate="%{x|%Y-%m-%d}<br>%{y:+.2f}% on average<br>%{customdata} predictions<extra></extra>"))
    apply_dark_theme(figure, height=230, bargap=0.25, showlegend=False)
    return figure.update_yaxes(ticksuffix="%", zeroline=True).update_xaxes(type="date", showgrid=False)


def _outdated_note(job: dict, outdated: int) -> dbc.Alert | None:
    """Says that the calculation has changed since, and offers to repeat the test and all others like it."""
    if not jobs.is_outdated(job):
        return None
    text = "This result comes from an earlier version of the calculation. Do not compare it with newer ones."
    if job["command"] == "verify":
        return dbc.Alert(f"{text} The days it looked at cannot be checked again in the same way.",
                         color="warning", className="py-2")
    return dbc.Alert([
        html.Div(text),
        html.Div([
            dbc.Button(icon_text("refresh-cw", label), id={"type": "bt-repeat", "index": index}, size="sm",
                       color="warning", outline=True)
            for label, index in (("Calculate again", job["id"]), (f"All {outdated} outdated tests", "all"))
            if index != "all" or outdated > 1
        ], className="card-tools mt-2"),
    ], color="warning", className="py-2")


def render_result(job: dict, outdated: int = 0) -> html.Div:
    """Outcome of a finished test. ``outdated`` is the number of tests that could be repeated."""
    result, command = job["result"], job["command"]
    body = {"run": _run_result, "tune": _tune_result, "verify": _verify_result}[command](result, job["id"])
    counts = result.get("publication_timing", {})
    labels = {"timestamp": "source time", "date": "date only", "updated": "update time",
              "observed": "first seen", "unknown": "unknown"}
    timing = ", ".join(f"{count:,} {labels.get(name, name)}" for name, count in sorted(counts.items()))
    excluded = result.get("left_out", {}).get("publication time unavailable")
    if excluded and result.get("exact_time"):
        timing += f". Excluded for missing source time: {excluded:,}"
    timing_note = html.Div(f"Publication timing of article–ticker pairs: {timing}", className="text-muted small mb-2")
    return html.Div([_outdated_note(job, outdated), timing_note if counts else None, *body,
                     html.Div(_EXPLANATION, className="text-muted small mt-3")])


def _run_result(result: dict, job_id: str) -> list:
    rows = [html.Tr([html.Td(horizon), *_card_cells(card), html.Td(_verdict(card["verdict"]))])
            for horizon, card in result["horizons"].items()]
    start, end = result["period"]
    left_out = ", ".join(f"{count} {reason}" for reason, count in result["left_out"].items())
    events = [html.Tr([html.Td(event_name(event)), html.Td(row["trades"]), html.Td(_share(row["hit_rate"])),
                       _gain(row["net_bps"])]) for event, row in result["by_event_type"].items()]
    content = [
        html.Div(f"{_values_text(result['parameters'])}. Articles from {start} to {end}"
                 + (f"; left out: {left_out}." if left_out else "."), className="mb-2"),
        _table(["Horizon", *_CARD_HEADERS, "Verdict"], rows, "Days", "Always up", "Range (95%)"),
    ]
    if events:
        content.append(dbc.Row([
            dbc.Col([
                html.H6(f"Average result per day, {result['horizon']} horizon"),
                dcc.Graph(figure=_day_figure(result["by_day"]), config=OVERVIEW_CONFIG),
            ], width=12, lg=7),
            dbc.Col([
                html.H6("By kind of news"),
                _table(["Event", "Predictions", "Right", "Per prediction"], events),
            ], width=12, lg=5),
        ], className="g-3 mt-2"))
    return content


def _tune_result(result: dict, job_id: str) -> list:
    rows = [html.Tr([html.Td("Live parameters"), *_card_cells(result["live"]), html.Td("\u2014")],
                    className="table-active")]
    rows += [html.Tr([html.Td(_values_text(row["parameters"])), *_card_cells(row),
                      html.Td(f"{row['thirds_better']} of 3")]) for row in result["results"]]
    recommended = result["recommended"]
    advice = dbc.Alert([
        html.Div(f"Worth a final check: {_values_text(recommended)}. The best of {result['combinations']} "
                 "combinations always looks a little better than it is."),
        dbc.Button("Use these values", id={"type": "bt-adopt", "index": job_id}, size="sm", color="info",
                   outline=True, className="mt-2"),
    ], color="info", className="py-2") if recommended else dbc.Alert(
        "No combination is reliably better. Keep the live parameters.", color="secondary", className="py-2")
    return [
        html.Div(f"{result['combinations']} combinations, {result['horizon']} horizon, best first", className="mb-2"),
        advice,
        _table(["Values", *_CARD_HEADERS, "Thirds better"], rows, "Days", "Right", "Always up", "Range (95%)"),
        html.Div("Thirds better: in how many thirds of the period the values beat the live ones. Less than 3 "
                 "points to luck.", className="text-muted small mt-2"),
    ]


def _verify_result(result: dict, job_id: str) -> list:
    rows = []
    for horizon, row in result["horizons"].items():
        rows.append(html.Tr([html.Td(f"{horizon} live"), *_card_cells(row["live"]), html.Td("")]))
        rows.append(html.Tr([html.Td(f"{horizon} changed"), *_card_cells(row["changed"]),
                             html.Td(_verdict(row["verdict"]))]))
    checks = result["earlier_holdout_checks"]
    return [
        html.Div(f"{_values_text(result['parameters'])}, compared with the live parameters on news since "
                 f"{result['holdout_from']}.", className="mb-2"),
        dbc.Alert(f"These days were already checked {checks} times, so this answer is weaker.",
                  color="warning", className="py-2") if checks else None,
        _table(["Horizon", *_CARD_HEADERS, "Verdict"], rows, "Days", "Right", "Always up", "Range (95%)"),
        html.Div("Nothing was changed in the live pipeline.", className="text-muted small mt-2"),
    ]


def _history_option(job: dict) -> dict:
    period = [argument.split("=", 1)[1] for argument in job["arguments"] if argument.startswith("--from=")]
    text = f"{local_time(datetime.fromisoformat(job['started'])):%m-%d %H:%M}  {_COMMAND_NAMES[job['command']]}"
    values = [argument.split("=", 1)[1] for argument in job["arguments"] if argument.startswith(("--set", "--grid"))]
    timing = ["source-stamped"] if "--exact-time" in job["arguments"] else []
    return {"value": job["id"], "label": ", ".join([text, *(f"from {day}" for day in period), *values, *timing,
                                                        *(["outdated"] if jobs.is_outdated(job) else [])])}


def parameter_inputs(names: list[str], known: dict[str, str]) -> html.Div | None:
    """One field per chosen parameter; ``known`` holds what was entered so far."""
    live = default_parameters()
    fields = []
    for name in names:
        if name not in PARAMETERS:
            continue
        low, high = PARAMETERS[name][3:]
        fields.append(dbc.Col([
            html.Label(_parameter_name(name), className="field-label"),
            dbc.Input(id={"type": "bt-value", "index": name}, size="sm", value=known.get(name, f"{live[name]:g}"),
                      placeholder="0.3, 0.4, 0.5"),
            html.Div(f"{low:g} to {high:g}, live {live[name]:g}", className="text-muted small"),
        ], width=6, md=4, lg=2))
    if not fields:
        return None
    return html.Div([
        dbc.Row(fields, className="g-3"),
        html.Div("One value for a test, several separated by commas for a comparison.",
                 className="text-muted small mt-1"),
    ], className="mb-3")


# --- callbacks ----------------------------------------------------------------

def _error(error: Exception) -> dbc.Alert:
    return dbc.Alert(str(error), color="warning", className="py-2")


_CONFIRM_ANALYZE = f"""
function(clicks, tokens) {{
    if (!clicks) {{ return [false, ""]; }}
    const articles = Math.round((tokens || 0) / {TOKENS_PER_ARTICLE});
    return [true, "This costs up to " + (tokens || 0).toLocaleString("en-US") + " tokens of your language model, "
        + "for about " + articles.toLocaleString("en-US") + " articles. Start the analysis?"];
}}
"""


def register_callbacks(app) -> None:
    """Register the callbacks of the backtest page."""
    app.clientside_callback(
        _CONFIRM_ANALYZE,
        Output("bt-confirm-analyze", "displayed"), Output("bt-confirm-analyze", "message"),
        Input("bt-analyze", "n_clicks"), State("bt-max-tokens", "value"),
        prevent_initial_call=True,
    )
    app.clientside_callback(
        "function(clicks) { return Boolean(clicks); }",
        Output("bt-confirm-verify", "displayed"), Input("bt-verify", "n_clicks"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("bt-data-message", "children"), Output("bt-data-started", "data"),
        Input("bt-fetch", "n_clicks"), Input("bt-import", "n_clicks"), Input("bt-prices", "n_clicks"),
        Input("bt-confirm-analyze", "submit_n_clicks"),
        State("bt-data-period", "start_date"), State("bt-data-period", "end_date"), State("bt-max-tokens", "value"),
        prevent_initial_call=True,
    )
    def start_data_job(fetch, copy, prices, analyze, start, end, max_tokens):
        command = {"bt-fetch": "fetch", "bt-import": "import", "bt-prices": "prices",
                   "bt-confirm-analyze": "analyze"}[dash.ctx.triggered_id]
        if not dash.ctx.triggered[0]["value"]:
            raise PreventUpdate
        try:
            return None, jobs.start(command, start, end, max_tokens=max_tokens)["id"]
        except jobs.JobError as error:
            return _error(error), dash.no_update

    @app.callback(
        Output("bt-test-message", "children"), Output("bt-test-started", "data"),
        Input("bt-run", "n_clicks"), Input("bt-tune", "n_clicks"), Input("bt-confirm-verify", "submit_n_clicks"),
        State("bt-test-period", "start_date"), State("bt-test-period", "end_date"), State("bt-horizon", "value"),
        State("bt-exact-time", "value"),
        State({"type": "bt-value", "index": ALL}, "value"), State({"type": "bt-value", "index": ALL}, "id"),
        prevent_initial_call=True,
    )
    def start_test_job(run, tune, verify, start, end, horizon, exact_time, values, ids):
        command = {"bt-run": "run", "bt-tune": "tune", "bt-confirm-verify": "verify"}[dash.ctx.triggered_id]
        if not dash.ctx.triggered[0]["value"]:
            raise PreventUpdate
        entered = {component["index"]: value for component, value in zip(ids, values, strict=True)}
        try:
            return None, jobs.start(command, start, end, horizon=horizon, values=entered, exact_time=exact_time)["id"]
        except jobs.JobError as error:
            return _error(error), dash.no_update

    @app.callback(
        Output("bt-stopped", "data"),
        Input({"type": "bt-stop", "index": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def stop_job(clicks):
        if not any(clicks) or not dash.ctx.triggered_id:
            raise PreventUpdate
        jobs.stop(dash.ctx.triggered_id["index"])
        return datetime.now(UTC).isoformat()

    @app.callback(
        Output("bt-data-job", "children"), Output("bt-test-job", "children"), Output("bt-poll", "disabled"),
        Output("bt-history", "options"), Output("bt-history", "value"), Output("bt-data-version", "data"),
        Input("bt-poll", "n_intervals"), Input("bt-data-started", "data"), Input("bt-test-started", "data"),
        Input("bt-stopped", "data"), Input("sim-subtabs", "active_tab"),
        State("bt-history", "options"), State("bt-history", "value"), State("bt-data-version", "data"),
        prevent_initial_call=True,
    )
    def follow_jobs(_ticks, _data, _test, _stopped, subtab, options, shown, version):
        if subtab != SUBTAB_ID:
            raise PreventUpdate
        data, test = jobs.latest(jobs.DATA), jobs.latest(jobs.TEST)
        running = [job for job in (data, test) if job and job["state"] == "running"]
        history = [_history_option(job) for job in jobs.finished_tests()]
        newest = history[0]["value"] if history else None
        known = {option["value"] for option in options or []}
        if newest in known or newest is None:
            history, newest = dash.no_update, dash.no_update  # keep the result the user looks at
        loaded = data["id"] if data and data["state"] != "running" else "opened"
        return (render_job(data), render_job(test), not running and not jobs.waiting(), history, newest,
                # A new database state; a job that has just started changes nothing yet
                dash.no_update if loaded == version or (version and loaded == "opened") else loaded)

    @app.callback(
        Output("bt-data-overview", "children"),
        Input("bt-data-version", "data"), Input("bt-refresh", "n_clicks"),
        prevent_initial_call=True,
    )
    def load_overview(_version, _clicks):
        try:
            return render_overview(jobs.data_status())
        except jobs.JobError as error:
            return html.Div(f"No overview: {error}", className="text-muted")

    @app.callback(Output("bt-result", "children"), Output("bt-result", "className"),
                  Input("bt-history", "value"), prevent_initial_call=True)
    def show_result(job_id):
        job = jobs.get(job_id)
        if not job or job["kind"] != jobs.TEST or job["state"] != "done":
            raise PreventUpdate
        return render_result(job, len(jobs.outdated_tests()) if jobs.is_outdated(job) else 0), ""

    @app.callback(
        Output("bt-test-message", "children", allow_duplicate=True),
        Output("bt-test-started", "data", allow_duplicate=True),
        Input({"type": "bt-repeat", "index": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def repeat_tests(clicks):
        if not any(clicks) or not dash.ctx.triggered_id:
            raise PreventUpdate
        index = dash.ctx.triggered_id["index"]
        try:
            return None, jobs.repeat(None if index == "all" else index)["id"]
        except jobs.JobError as error:
            return _error(error), dash.no_update

    @app.callback(
        Output("bt-parameters", "value"), Output("bt-preset", "data"),
        Output("bt-exact-time", "value"),
        Input({"type": "bt-adopt", "index": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def adopt_recommendation(clicks):
        if not any(clicks) or not dash.ctx.triggered_id:
            raise PreventUpdate
        job = jobs.get(dash.ctx.triggered_id["index"])
        recommended = ((job or {}).get("result") or {}).get("recommended")
        if not recommended:
            raise PreventUpdate
        return (list(recommended), {name: f"{value:g}" for name, value in recommended.items()},
                "--exact-time" in job["arguments"])

    @app.callback(
        Output("bt-parameter-inputs", "children"),
        Input("bt-parameters", "value"), Input("bt-preset", "data"),
        State({"type": "bt-value", "index": ALL}, "value"), State({"type": "bt-value", "index": ALL}, "id"),
        prevent_initial_call=True,
    )
    def show_parameter_inputs(names, preset, values, ids):
        known = {component["index"]: value for component, value in zip(ids, values, strict=True)}
        if any(trigger["prop_id"].startswith("bt-preset") for trigger in dash.ctx.triggered):
            known |= preset or {}
        return parameter_inputs(names or [], known)
