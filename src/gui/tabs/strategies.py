"""Strategies tab: known trading strategies with instructions, filters and what our own tests say.

The strategies are in ``config/strategies``, their rules in ``src/strategies/rules``. The
tests run in Simulations > Strategies and news.
"""
from collections import Counter
from datetime import date

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, dcc, html, no_update
from dash.exceptions import PreventUpdate

from src.gui.tabs.backtest import render_job
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.key_figures import counted
from src.gui.utils.strategy_style import evidence_mark, percent, verdict_badge
from src.gui.utils.ticks import tab_opened
from src.gui.utils.time_format import local_time
from src.models.database import utc_now
from src.services import backtest_jobs as jobs
from src.strategies.catalog import (
    DIFFICULTIES,
    DIRECTIONS,
    EVIDENCE,
    STYLES,
    Strategy,
    load_strategies,
)
from src.strategies.outlook import Window, next_windows
from src.strategies.rules import OPEN
from src.strategies.universe import company_names

STYLE_ICONS = {"scalping": "zap", "day": "clock", "swing": "trending-up", "position": "layers"}
POLL_MS = 2000
_STOCKS_SHOWN = 15
_SHORT_LIST = 20  # up to this many strategies, the categories are open
SORTINGS = {"category": "Category", "signals": "Signals first", "test": "Best in our test"}


def _options(names: dict[str, str]) -> list[dict]:
    return [{"label": label, "value": value} for value, label in names.items()]


def _filter(label: str, component_id: str, options: list[dict], placeholder: str) -> dbc.Col:
    return dbc.Col([
        dbc.Label(label, html_for=component_id),
        dcc.Dropdown(id=component_id, options=options, multi=True, placeholder=placeholder),
    ], md=True)


def create_layout() -> dbc.Container:
    categories = dict.fromkeys(strategy.category for strategy in load_strategies().values())
    return dbc.Container([
        dcc.Store(id="strategy-signals-job"),
        dcc.Interval(id="strategy-signals-poll", interval=POLL_MS, disabled=True),
        _card(categories),
    ], fluid=True)


def _card(categories) -> dbc.Card:
    return dbc.Card([
        dbc.CardHeader([
            html.H5("Trading strategies"),
            html.Div([
                html.Span(id="strategy-count", className="text-muted small"),
                dbc.Button(icon_text("refresh-cw", "Check signals"), id="strategy-signals-run", color="primary", size="sm",
                           n_clicks=0, title="What the rules say after the last close, for large US stocks"),
                dbc.Button(icon_text("flask-conical", "Compare with news"), id={"type": "strategy-test", "index": ""},
                           color="primary", outline=True, size="sm", n_clicks=0),
            ], className="card-tools"),
        ]),
        dbc.CardBody([
            dbc.Checklist(
                id="strategy-styles", value=list(STYLES), inline=True, className="cal-choice mb-2",
                inputClassName="btn-check", labelClassName="btn btn-sm btn-outline-secondary",
                labelCheckedClassName="active",
                options=[{"label": icon_text(STYLE_ICONS[value], label), "value": value}
                         for value, label in STYLES.items()]),
            dbc.Row([
                _filter("Category", "strategy-categories", _options({name: name for name in categories}), "All..."),
                _filter("Evidence", "strategy-evidence", _options(EVIDENCE), "Any..."),
                _filter("Difficulty", "strategy-difficulty", _options(DIFFICULTIES), "Any..."),
                dbc.Col([
                    dbc.Label("Search", html_for="strategy-search"),
                    dbc.Input(id="strategy-search", type="text", debounce=400, placeholder="Name, rule, Hexensabbat..."),
                ], md=True),
                dbc.Col(dbc.Switch(id="strategy-testable", label="Only tested ones", value=False, className="mb-1"),
                        md="auto", className="d-flex align-items-end"),
                dbc.Col([
                    dbc.Label("Order", html_for="strategy-order"),
                    dcc.Dropdown(id="strategy-order", options=_options(SORTINGS), value="category", clearable=False),
                ], md=2),
            ]),
        ], className="filter-bar"),
        dbc.CardBody([
            html.Div(id="strategy-signals-status"),
            html.P("Evidence rates what studies found, not our own test. Signals show what a rule would do; they "
                   "are no advice, and no strategy promises a profit.",
                   className="text-muted small"),
            html.Div(id="strategy-list", className="load-area"),
        ]),
    ])


def filter_strategies(styles, categories, evidence, difficulty, search: str, only_testable: bool) -> list[Strategy]:
    words = (search or "").casefold().split()

    def fits(strategy: Strategy) -> bool:
        text = " ".join((strategy.name, *strategy.aliases, strategy.category, strategy.summary, strategy.entry,
                         strategy.exit, *strategy.steps)).casefold()
        return (strategy.style in (styles or ()) and (not categories or strategy.category in categories)
                and (not evidence or strategy.evidence in evidence)
                and (not difficulty or strategy.difficulty in difficulty)
                and (not only_testable or strategy.rule is not None) and all(word in text for word in words))

    return [strategy for strategy in load_strategies().values() if fits(strategy)]


def latest_results() -> dict[str, dict]:
    """The newest result of every strategy: ``alone`` over years, and ``news`` with its horizon."""
    found: dict[str, dict] = {}
    for job in jobs.finished_tests(kind=jobs.STRATEGIES):
        result, outdated = job["result"], jobs.is_outdated(job)
        for name, card in result["alone"]["rows"].items():
            found.setdefault(name, {}).setdefault("alone", {**card, "outdated": outdated})
        for name, row in result["news"].get("rows", {}).items():
            found.setdefault(name, {}).setdefault("news", {**row, "horizon": result["horizon"], "outdated": outdated})
    return found


def latest_signals() -> dict | None:
    found = jobs.finished_tests(1, jobs.SIGNALS)
    return found[0]["result"] if found else None


def order_strategies(strategies: list[Strategy], order: str, results: dict, signals: dict) -> list[Strategy]:
    if order == "signals":
        return sorted(strategies, key=lambda s: -_number(signals.get(s.id)))
    if order == "test":
        return sorted(strategies, key=lambda s: -results.get(s.id, {}).get("alone", {}).get("net_bps_low", -1e9))
    return strategies


def _number(signal: dict | None) -> int:
    return len(signal["buy"]) + len(signal["short"]) if signal else 0


def _stocks(label: str, symbols: list[str]) -> html.Div | None:
    if not symbols:
        return None
    names = company_names()
    more = len(symbols) - _STOCKS_SHOWN
    return html.Div([html.Strong(f"{label} ({len(symbols)})"),
                     *(company_label(symbol, names.get(symbol)) for symbol in symbols[:_STOCKS_SHOWN]),
                     html.Span(f"and {more} more", className="text-muted") if more > 0 else None],
                    className="strategy-stocks")


def now_part(strategy: Strategy, signal: dict | None, window: Window | None, signals: dict | None,
             today: date) -> html.Div | None:
    """What the rule would do next."""
    if window:
        text = (f"Running since {window.buy:%d %b}: the rule sells the S&P 500 fund at the close of {window.sell:%a, %d %b}."
                if window.buy < today else
                f"Next: the rule buys the S&P 500 fund at the close of {window.buy:%a, %d %b} and sells it at the close "
                f"of {window.sell:%a, %d %b}.")
        return html.Div([html.H6("Now"), html.Div(text)], className="strategy-now")
    if strategy.rule and strategy.rule.kind == OPEN:
        return html.Div([html.H6("Now"), html.Div("Decided by the open of each day, so there is no signal before.")],
                        className="strategy-now")
    if signal is None:
        return None
    opening = date.fromisoformat(signals["trade_on"])
    held = f" {counted(signal['held'], 'position')} from earlier signals would still be open." if signal["held"] else ""
    return html.Div([
        html.H6(f"Signals for the open of {opening:%a, %d %b}"),
        _stocks("Buy", signal["buy"]), _stocks("Sell short", signal["short"]),
        html.Div(("" if _number(signal) else "No new signal.") + held, className="text-muted mt-1"),
    ], className="strategy-now")


def signals_note(signals: dict | None, today: date) -> html.Div | None:
    if signals is None:
        return html.P("The signals have not been checked yet.", className="text-muted small")
    as_of, opening = (date.fromisoformat(signals[key]) for key in ("as_of", "trade_on"))
    text = f"Signals after the close of {as_of:%a, %d %b}, for {signals['stocks']} large US stocks."
    if opening < today:
        return html.P(f"{text} They are out of date; check them again.", className="text-warning small")
    return html.P(text, className="text-muted small")


def _part(title: str, *content) -> html.Div:
    return html.Div([html.H6(title), *content], className="strategy-part")


def _test_part(strategy: Strategy, result: dict) -> html.Div:
    rows = []
    if card := result.get("alone"):
        rows.append(html.Div([
            verdict_badge(card["verdict"]),
            html.Span(f" Alone since {card['from'][:4]}: {percent(card.get('net_bps'))} per trade against the average, "
                      f"after costs, {counted(card['trades'], 'trade')}"),
        ], className="small mb-1"))
    if row := result.get("news"):
        together = row["together"]
        rows.append(html.Div([
            verdict_badge(row["verdict"]),
            html.Span(f" With news ({row['horizon']}): {percent(together.get('net_bps'))} per trade, "
                      f"{counted(together['trades'], 'trade')}"),
        ], className="small mb-1"))
    if any(part.get("outdated") for part in result.values()):
        rows.append(html.Div("From an earlier version of the calculation. Compare it again for a current result.",
                             className="small text-warning mb-1"))
    return _part(
        "Our test", html.P(strategy.test_note, className="small text-muted mb-1"), *rows,
        dbc.Button(icon_text("flask-conical", "Compare with news"), id={"type": "strategy-test", "index": strategy.id},
                   color="primary", outline=True, size="sm", n_clicks=0) if strategy.rule else None)


def strategy_card(strategy: Strategy, result: dict, now: html.Div | None = None, number: int = 0,
                  running: bool = False) -> html.Details:
    return html.Details([
        html.Summary([
            icon(STYLE_ICONS[strategy.style], "strategy-icon", title=STYLES[strategy.style]),
            html.Div([
                html.Div([html.Strong(strategy.name),
                          html.Small(", ".join(strategy.aliases), className="text-muted ms-2")]),
                html.Div(strategy.summary, className="small text-muted"),
            ], className="strategy-name"),
            html.Div([
                dbc.Badge(counted(number, "signal"), color="primary") if number else None,
                dbc.Badge("Running", color="primary") if running else None,
                dbc.Badge(strategy.category, color="secondary"),
                evidence_mark(strategy.evidence, "Evidence"),
                verdict_badge(result["alone"]["verdict"]) if "alone" in result and not result["alone"].get("outdated") else None,
            ], className="strategy-badges"),
        ]),
        html.Div([
            now,
            html.Div([
                _part("What to do", html.Ol([html.Li(step) for step in strategy.steps])),
                _part("Risks", html.Ul([html.Li(risk) for risk in strategy.risks])),
            ]),
            html.Div([
                _part("Entry", html.P(strategy.entry)),
                _part("Exit", html.P(strategy.exit)),
                html.Div([
                    html.Div([html.Span(label), html.Strong(value)], className="kv-row") for label, value in (
                        ("Direction", DIRECTIONS[strategy.direction]), ("Holding time", strategy.holding),
                        ("Difficulty", DIFFICULTIES[strategy.difficulty]))
                ]),
            ]),
            html.Div([
                _part("What studies say", html.P(strategy.evidence_note), html.Ul([
                    html.Li(html.A(source["title"], href=source["url"], target="_blank", rel="noopener noreferrer"))
                    for source in strategy.sources])),
                _test_part(strategy, result),
            ]),
        ], className="strategy-body"),
    ], className="strategy")


def number_of(strategies: int) -> str:
    return f"{strategies} {'strategy' if strategies == 1 else 'strategies'}"


def by_category(strategies: list[Strategy], cards: list, now: dict[str, str], is_open: bool) -> list[html.Details]:
    """The cards below their categories. ``now``: what a strategy has to say today, named in the heading."""
    groups: dict[str, list] = {}
    for strategy, card in zip(strategies, cards, strict=True):
        groups.setdefault(strategy.category, []).append((strategy, card))
    return [html.Details([
        html.Summary([
            html.Span(category, className="strategy-group-name"),
            html.Small(number_of(len(members)), className="text-muted"),
            *(dbc.Badge(f"{number} {text}", color="primary")
              for text, number in Counter(now[strategy.id] for strategy, _ in members if strategy.id in now).items()),
        ]),
        *(card for _, card in members),
    ], open=is_open, className="strategy-group") for category, members in groups.items()]


def register_callbacks(app) -> None:
    @app.callback(
        Output("strategy-list", "children"), Output("strategy-count", "children"),
        tab_opened("strategies"), Input("strategy-styles", "value"), Input("strategy-categories", "value"),
        Input("strategy-evidence", "value"), Input("strategy-difficulty", "value"), Input("strategy-search", "value"),
        Input("strategy-testable", "value"), Input("strategy-order", "value"), Input("strategy-signals-job", "data"),
        prevent_initial_call=True,
    )
    @safe_callback(default_return=("Could not be loaded. Details are in the server log.", ""))
    def update_list(_opened, styles, categories, evidence, difficulty, search, only_testable, order, _job):
        shown = filter_strategies(styles, categories, evidence, difficulty, search, bool(only_testable))
        results = latest_results()
        found, today = latest_signals(), local_time(utc_now()).date()
        fresh = found if found and date.fromisoformat(found["trade_on"]) >= today else None
        signals, coming = fresh["rows"] if fresh else {}, next_windows(today)
        cards, news = [], {}
        ordered = order_strategies(shown, order, results, signals)
        for strategy in ordered:
            signal, window = signals.get(strategy.id), coming.get(strategy.id)
            cards.append(strategy_card(
                strategy, results.get(strategy.id, {}), now_part(strategy, signal, window, fresh, today),
                _number(signal), window is not None and window.buy < today))
            if _number(signal):
                news[strategy.id] = "with signals"
            elif window is not None and window.buy < today:
                news[strategy.id] = "running"
        number = len(shown)
        if order == "category":
            # Whoever looks for something sees what was found
            cards = by_category(ordered, cards, news, bool(categories or (search or "").strip()) or number <= _SHORT_LIST)
        return (cards or html.P("No strategy fits these filters.", className="text-muted"),
                number_of(number))

    @app.callback(
        Output("strategy-signals-status", "children"), Output("strategy-signals-poll", "disabled"),
        Output("strategy-signals-job", "data"),
        tab_opened("strategies"), Input("strategy-signals-run", "n_clicks"),
        Input("strategy-signals-poll", "n_intervals"), Input("bt-stopped", "data"),
        State("strategy-signals-job", "data"),
        prevent_initial_call=True,
    )
    def check_signals(_opened, _clicks, _ticks, _stopped, shown):
        error = None
        if dash.ctx.triggered_id == "strategy-signals-run":
            try:
                jobs.start("signals")
            except jobs.JobError as problem:
                error = dbc.Alert(f"Not started: {problem}.", color="warning", className="py-2")
        job = jobs.latest(jobs.SIGNALS)
        running = bool(job and job["state"] == "running")
        finished = job["id"] if job and job["state"] == "done" else None
        note = signals_note(latest_signals(), local_time(utc_now()).date())
        return [error, render_job(job), note], not running, no_update if finished in (None, shown) else finished

    @app.callback(
        Output("tabs", "active_tab", allow_duplicate=True), Output("sim-subtabs", "active_tab", allow_duplicate=True),
        Output("strategy-chosen", "value"),
        Input({"type": "strategy-test", "index": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def open_comparison(_clicks):
        # New cards also trigger this callback, without a click
        if not dash.ctx.triggered_id or not dash.ctx.triggered[0]["value"]:
            raise PreventUpdate
        chosen = dash.ctx.triggered_id["index"]
        return "simulations", "sim-tab-strategies", [chosen] if chosen else []
