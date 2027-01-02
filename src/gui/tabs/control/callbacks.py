"""Control tab: callbacks."""

import logging
import sys
from pathlib import Path

import dash
from dash import Input, Output, State, html
from sqlalchemy.orm import Session

from src.gui.components import action_toast
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.icons import icon_text
from src.gui.utils.ticks import live_callback, tab_tick
from src.models.database import engine as _engine
from src.services.backlog import count_backlog
from src.utils.activity_logger import activity_logger
from src.utils.cache import cached_query
from src.utils.pipeline_control import is_pipeline_paused, set_pipeline_paused

from .layout import _SINGLE_AGENTS, BACKFILL_PHASES, phase_options
from .processes import (
    IS_WINDOWS,
    _coerce_batch_size,
    _is_changing,
    _request_continuous_pipeline_stop,
    _requested_state,
    _resolve_continuous_pipeline_state,
    open_terminal_with_command,
)
from .runs import (
    _PIPELINE_OUTPUTS,
    _RSS_TITLE,
    _RUNS,
    _backfill_args,
    _launch_wrapper,
    _rss_result,
    _run_view,
    _start_run,
    get_recent_executions,
)

logger = logging.getLogger(__name__)


_TOAST = Output("action-toast-area", "children", allow_duplicate=True)


@cached_query(key_prefix="control:backlog", ttl=30)
def _load_backlog(engine) -> dict[str, int]:
    with Session(engine) as db:
        return count_backlog(db)


def register_worker_callbacks(app) -> None:
    @app.callback(
        [
            Output("continuous-pipeline-state", "data"),
            _TOAST,
        ],
        [Input("btn-start-continuous", "n_clicks"), Input("btn-stop-continuous", "n_clicks")],
        prevent_initial_call=True,
    )
    def control_continuous_pipeline(start_clicks, stop_clicks):
        def failed(text):
            return dash.no_update, action_toast(text, "danger")

        ctx = dash.callback_context
        if not ctx.triggered:
            return dash.no_update
        button_id = ctx.triggered[0]["prop_id"].split(".")[0]
        if button_id == "btn-start-continuous":
            logger.info("Starting continuous pipeline with Python: %s", sys.executable)

            # Use platform-specific wrapper
            if IS_WINDOWS:
                wrapper_script = Path("scripts/run_continuous_pipeline_wrapper.bat").absolute()
            else:
                wrapper_script = Path("scripts/run_continuous_pipeline_wrapper.sh").absolute()

            if not wrapper_script.exists():
                error_msg = f"Wrapper script not found: {wrapper_script}"
                activity_logger.log_activity(error_msg, "ERROR")
                logger.error(error_msg)
                return failed("The pipeline could not be started. Details are in the server log.")
            try:
                set_pipeline_paused(False)
                process = open_terminal_with_command(wrapper_script, [], "ANPS-TradeMeUp Pipeline")
                logger.info("Started pipeline with PID: %s", process.pid)
                activity_logger.log_activity(
                    "Continuous Pipeline console opened - Check the new terminal window",
                    "SUCCESS",
                )
                logger.info("Pipeline console started with PID: %s", process.pid)
                return _requested_state(True), action_toast(
                    "The pipeline was started. It collects and analyses news until you stop it.", "success")
            except Exception as e:
                activity_logger.log_activity(f"Failed to start continuous pipeline: {e}", "ERROR")
                logger.error("Failed to start: %s", e, exc_info=True)
                return failed("The pipeline could not be started. Details are in the server log.")
        if button_id == "btn-stop-continuous":
            try:
                was_running = _resolve_continuous_pipeline_state()["running"]
                _request_continuous_pipeline_stop()
            except Exception as exc:
                logger.error("Could not request pipeline stop (%s)", type(exc).__name__)
                return failed("The pipeline could not be stopped. Details are in the server log.")
            activity_logger.log_activity(
                "Continuous Pipeline stop requested via shared control signal",
                "INFO",
            )
            text = ("The pipeline stops as soon as its current step is done." if was_running
                    else "No pipeline was running.")
            return _requested_state(False), action_toast(text, "info")
        return dash.no_update

    # Every five seconds in every window: the browser is only sent what changed
    @live_callback(
        app,
        [
            Output("continuous-status", "children"),
            Output("btn-pause-continuous", "disabled"),
            Output("btn-pause-continuous", "style"),
            Output("btn-resume-continuous", "style"),
            Output("btn-start-continuous", "disabled"),
            Output("btn-stop-continuous", "disabled"),
        ],
        [
            # Not the tick of a tab: the top bar is visible in all of them
            Input("interval-component", "n_intervals"),
            Input("continuous-pipeline-state", "data"),
            Input("btn-pause-continuous", "n_clicks"),
            Input("btn-resume-continuous", "n_clicks"),
        ],
        prevent_initial_call=False,
    )
    def update_continuous_status(n, state, pause_clicks, resume_clicks):
        # Two buttons instead of a toggle: a click on an outdated page must not
        # do the opposite of its label.
        try:
            if dash.ctx.triggered_id == "btn-pause-continuous" and pause_clicks:
                set_pipeline_paused(True)
            elif dash.ctx.triggered_id == "btn-resume-continuous" and resume_clicks:
                set_pipeline_paused(False)
            paused = is_pipeline_paused()
        except Exception as exc:
            logger.error("Could not read or change the pipeline pause (%s)", type(exc).__name__)
            raise dash.exceptions.PreventUpdate from exc

        running = _resolve_continuous_pipeline_state()["running"]
        changing = _is_changing(state, running)
        if changing:
            pill = html.Div(icon_text("loader-circle", "Starting" if state["running"] else "Stopping"), className="status-pill")
        elif paused:
            pill = html.Div(icon_text("pause", "Auto paused"), className="status-pill text-warning")
        elif running:
            pill = html.Div(icon_text("refresh-cw", "Auto mode"), className="status-pill text-success")
        else:
            pill = html.Div(icon_text("square", "Manual mode"), className="status-pill")
        shown, hidden = {}, {"display": "none"}
        return (pill, not running, hidden if paused else shown, shown if paused else hidden,
                running or changing, changing and not state["running"])


def register_run_callbacks(app) -> None:
    @app.callback(
        [_TOAST, Output("rss-fetch-watch", "disabled", allow_duplicate=True)],
        Input("btn-fetch-rss-only", "n_clicks"),
        prevent_initial_call=True,
    )
    def fetch_rss_only(n_clicks):
        if not n_clicks:
            return dash.no_update
        try:
            run = _start_run("run_rss_fetch_wrapper", ["--once"], title=_RSS_TITLE, details="one fetch of all feeds")
        except OSError:
            return action_toast("The RSS fetch could not be started. Details are in the server log.", "danger"), True
        if run is None:
            return action_toast(f"Not started: {_RUNS[-1]['title']} is still running.", "warning"), dash.no_update
        return action_toast("Fetching the RSS feeds...", "info"), False

    @app.callback(
        [_TOAST, Output("rss-fetch-watch", "disabled", allow_duplicate=True)],
        Input("rss-fetch-watch", "n_intervals"),
        prevent_initial_call=True,
    )
    def report_rss_fetch(_n):
        run = next((run for run in reversed(_RUNS) if run["title"] == _RSS_TITLE), None)
        if run is not None and run["code"] is None:
            raise dash.exceptions.PreventUpdate
        if run is None or run is not _RUNS[-1]:  # its output is gone
            return dash.no_update, True
        return action_toast(*_rss_result(run)), True

    @app.callback(
        Output("btn-run-single-agent", "disabled"),
        Input("agent-selector", "value"),
        prevent_initial_call=True,
    )
    def toggle_single_agent_button(selected_agent):
        return selected_agent is None

    @app.callback(_PIPELINE_OUTPUTS, tab_tick("control"), prevent_initial_call=True)
    def update_pipeline_log(n):
        return _run_view()

    @app.callback(
        _PIPELINE_OUTPUTS,
        Input("btn-run-full-pipeline", "n_clicks"),
        [State("slider-article-limit", "value"), State("check-verbose", "value")],
        prevent_initial_call=True,
    )
    def run_full_pipeline(n_clicks, limit, verbose):
        if not n_clicks:
            return dash.no_update
        limit = _coerce_batch_size(limit, default=10, maximum=50)
        args = ["--limit", str(limit)]
        if "verbose" in (verbose or []):
            args.append("--verbose")
        return _launch_wrapper("run_mvp_pipeline_wrapper", args, title="Full Pipeline", details=f"{limit} articles")

    @app.callback(
        _PIPELINE_OUTPUTS,
        Input("btn-run-quick-test", "n_clicks"),
        prevent_initial_call=True,
    )
    def run_quick_test(n_clicks):
        if not n_clicks:
            return dash.no_update
        return _launch_wrapper("run_mvp_pipeline_wrapper", ["--quick"], title="Quick Test", details="3 articles")

    @app.callback(
        _PIPELINE_OUTPUTS,
        Input("btn-run-single-agent", "n_clicks"),
        [State("agent-selector", "value"), State("slider-backfill-batch", "value")],
        prevent_initial_call=True,
    )
    def run_single_agent(n_clicks, agent, batch_size):
        if not n_clicks or agent not in _SINGLE_AGENTS:
            return dash.no_update
        title, phase = _SINGLE_AGENTS[agent]
        if phase is None:
            return _launch_wrapper("run_rss_fetch_wrapper", ["--once"], title=title, details="one fetch of all feeds")
        return _launch_wrapper("run_backfill_wrapper", _backfill_args([phase], batch_size),
                               title=title, details="articles it has not processed")

    @app.callback(
        _PIPELINE_OUTPUTS,
        Input("btn-run-full-backfill", "n_clicks"),
        State("slider-backfill-batch", "value"),
        prevent_initial_call=True,
    )
    def run_full_backfill(n_clicks, batch_size):
        if not n_clicks:
            return dash.no_update
        return _launch_wrapper("run_backfill_wrapper", _backfill_args(BACKFILL_PHASES, batch_size),
                               title="Full Backfill", details="all analyses")

    @app.callback(
        _PIPELINE_OUTPUTS,
        Input("btn-run-selective-backfill", "n_clicks"),
        [State("check-backfill-phases", "value"), State("slider-backfill-batch", "value")],
        prevent_initial_call=True,
    )
    def run_selective_backfill(n_clicks, selected_phases, batch_size):
        phases = [phase for phase in BACKFILL_PHASES if phase in (selected_phases or [])]
        if not n_clicks or not phases:
            return dash.no_update
        return _launch_wrapper("run_backfill_wrapper", _backfill_args(phases, batch_size),
                               title="Selective Backfill", details=", ".join(BACKFILL_PHASES[phase] for phase in phases))

    @live_callback(app, Output("check-backfill-phases", "options"), tab_tick("control"), prevent_initial_call=True)
    @safe_callback()
    def update_backlog(_tick):
        return phase_options(_load_backlog(_engine))

    @live_callback(
        app,
        Output("recent-executions", "children"),
        tab_tick("control"),
        prevent_initial_call=True,
    )
    def update_recent_executions_cb(n):
        return get_recent_executions()
