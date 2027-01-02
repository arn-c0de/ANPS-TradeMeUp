"""Trade tab: callbacks."""
from dash import Input, Output, State
from dash.exceptions import PreventUpdate

from src.gui.tabs.portfolio.advice import _settings
from src.gui.tabs.portfolio.common import DEFAULT_BASE
from src.gui.utils.callbacks import handle_private_callback_error, safe_callback
from src.gui.utils.ticks import live_callback, require_active_tab, tab_tick
from src.models.database import utc_now
from src.services import backtest_jobs as jobs
from src.services.day_trading import DAY_RISK, trading_session
from src.services.market_crisis import STOCKS
from src.services.market_data import serve_stale
from src.services.market_entry import MARKETS

from .data import load_board
from .reminder import register_reminder
from .views import day_view, figures, orders_view, session_line, strategies_view, timetable

TAB = "trade"


def register_callbacks(app) -> None:
    register_reminder(app)

    @live_callback(
        app,
        [Output("trade-session", "children"), Output("trade-figures", "children"), Output("trade-orders", "children"),
         Output("trade-day", "children"), Output("trade-strategies", "children")],
        [tab_tick(TAB), Input("portfolio-changed", "data"), Input("trade-signals-started", "data"),
         Input("trade-day-risk", "value")],
        # Changed in another tab, and read again when this one is opened
        [State("tabs", "active_tab"), *(State(f"portfolio-{name}", "value") for name in (
            "base", "budget", "emergency-mode", "entry-market", "emergency-needed", "limit-position", "limit-sector",
            "limit-risk", "fee-order", "whole-shares"))],
        prevent_initial_call=True,
        on_error=handle_private_callback_error,
    )
    @serve_stale()
    def update_board(tick, _changed, started, day_risk, active_tab, base, budget, mode, market, needed, *settings):
        if not tick:  # the saved fields of the Portfolio tab also report when the page loads
            raise PreventUpdate
        require_active_tab(active_tab, TAB)
        now, base = utc_now(), base or DEFAULT_BASE
        risk = min(max(DAY_RISK if day_risk is None else day_risk / 100, 0.0), 1.0)
        board = load_board(now, base, budget, *_settings(*settings), mode, market if market in MARKETS else STOCKS, needed, risk)
        job = jobs.latest(jobs.SIGNALS)
        return (session_line(board.session, now), figures(board, base), orders_view(board, base), day_view(board, base),
                strategies_view(board, base, bool(job and job["state"] == "running"), (started or {}).get("problem")))

    @live_callback(app, Output("trade-times", "children"), [tab_tick(TAB), Input("trade-times-all", "value")],
                   prevent_initial_call=True)
    def update_times(_tick, show_all):
        return timetable(trading_session(utc_now()), bool(show_all))

    @app.callback(Output("trade-signals-started", "data"), Input("trade-signals-run", "n_clicks"), prevent_initial_call=True)
    @safe_callback()
    def check_signals(clicks):
        if not clicks:
            raise PreventUpdate
        try:
            jobs.start("signals")
        except jobs.JobError as problem:
            return {"clicks": clicks, "problem": str(problem)}
        return {"clicks": clicks}
