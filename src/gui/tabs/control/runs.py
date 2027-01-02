"""Control tab: runs started from the dashboard, their state and output."""

import logging
import os
import re
import subprocess
import threading
from collections import deque
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
from dash import Output, html

from src.gui.utils.time_format import local_time
from src.models.database import utc_now
from src.utils.activity_logger import activity_logger
from src.utils.file_tail import tail_lines
from src.utils.local_files import open_local_file
from src.utils.redact import redact_text

from .layout import BACKFILL_PHASES
from .processes import (
    IS_WINDOWS,
    PROJECT_ROOT,
    _coerce_batch_size,
    _validate_args,
    open_terminal_with_command,
)

logger = logging.getLogger(__name__)


def get_recent_executions():
    """The runs started from this tab since the dashboard was started, newest first."""
    runs = list(_RUNS)[::-1]
    if not runs:
        return html.Small("No run since the dashboard was started.", className="text-muted")
    rows = []
    for run in runs:
        label, color = _run_status(run)
        rows.append(html.Tr([
            html.Td(local_time(run["started"]).strftime("%m-%d %H:%M"), className="text-muted"),
            html.Td(run["title"]),
            html.Td(_duration(run), className="text-end"),
            html.Td(dbc.Badge(label, color=color), className="text-end"),
        ]))
    return dbc.Table([
        html.Thead(html.Tr([html.Th("Started"), html.Th("Run"), html.Th("Duration", className="text-end"),
                            html.Th("Result", className="text-end")])),
        html.Tbody(rows),
    ], size="sm", className="mb-0")


# What every launcher updates; matches the tuple returned by _run_view.
_PIPELINE_OUTPUTS = [
    Output("pipeline-log", "children", allow_duplicate=True),
    Output("badge-pipeline-status", "children", allow_duplicate=True),
    Output("badge-pipeline-status", "color", allow_duplicate=True),
    Output("pipeline-status-display", "children", allow_duplicate=True),
]


# Lines without a message: blank, or only "====" or "----" after the time and level
_SEPARATOR_RE = re.compile(r"(?:^|[:\]] |- )\s*[-=]{5,}\s*$|^\s*$|(?:\] INFO:|- INFO -)\s*$")


# Output of the latest run
_RUN_LOG = Path("logs") / "pipeline_output.log"


# The dashboard is a single process, so the runs it started can be kept here
_RUNS: deque[dict] = deque(maxlen=10)


_RUNS_LOCK = threading.Lock()


def _watch_run(run: dict) -> None:
    """Wait for the end of a run, however it ends."""
    code = run["process"].wait()
    run["ended"] = utc_now()
    run["code"] = code
    if code == 0:
        activity_logger.log_activity(f"{run['title']} finished", "SUCCESS")
    else:
        activity_logger.log_activity(f"{run['title']} failed with exit code {code}", "ERROR")


def _run_status(run: dict) -> tuple[str, str]:
    if run["code"] is None:
        return "RUNNING", "warning"
    return ("COMPLETED", "success") if run["code"] == 0 else ("FAILED", "danger")


def _duration(run: dict) -> str:
    seconds = int(((run["ended"] or utc_now()) - run["started"]).total_seconds())
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def _read_run_log(count: int) -> list[str]:
    try:
        return tail_lines(_RUN_LOG, count)
    except OSError:
        return []


def _run_view(note: str | None = None) -> tuple:
    """Log, badge text, badge color and status of the latest run: _PIPELINE_OUTPUTS values."""
    if not _RUNS:
        return dash.no_update, dash.no_update, dash.no_update, dash.no_update
    run = _RUNS[-1]
    label, color = _run_status(run)
    if IS_WINDOWS:
        log = "The output is shown in the console window of the run."
    else:
        lines = _read_run_log(400)
        log = "\n".join(redact_text(line) for line in lines if not _SEPARATOR_RE.search(line))
    status = [
        html.P([html.Strong(run["title"]), html.Span(f" · {run['details']}", className="text-muted")], className="mb-1"),
        html.Small(f"Started {local_time(run['started']):%H:%M:%S}, "
                   f"{'running for' if run['code'] is None else 'took'} {_duration(run)}", className="text-muted"),
    ]
    if run["code"]:
        status.append(html.P(f"Ended with exit code {run['code']}. The reason is in the log below.",
                             className="text-danger small mt-1 mb-0"))
    if note:
        status.append(html.P(note, className="text-warning small mt-1 mb-0"))
    return log, label, color, status


def _start_run(script: str, args: list[str], *, title: str, details: str) -> dict | None:
    """Run a wrapper script from ``scripts/`` in the background.

    Returns the run, or None if another one has not ended. Raises OSError if it cannot be started.

    Args:
        script: Wrapper name without its platform-specific extension
        args: Arguments passed to the wrapper
        title: Name of the run in the status, the history and the activity log
        details: What was chosen for it, in a few words
    """
    wrapper = PROJECT_ROOT / "scripts" / f"{script}.{'bat' if IS_WINDOWS else 'sh'}"
    args = _validate_args(args)
    with _RUNS_LOCK:
        # Two runs would write to the same log, and the second could not get the pipeline lock
        if _RUNS and _RUNS[-1]["code"] is None:
            return None
        try:
            if IS_WINDOWS:
                process = open_terminal_with_command(wrapper, args, title)
            else:
                _RUN_LOG.parent.mkdir(exist_ok=True)
                with open(_RUN_LOG, "wb", opener=open_local_file) as output:
                    process = subprocess.Popen(
                        [str(wrapper), *args], cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL,
                        stdout=output, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUNBUFFERED": "1"},
                    )
        except OSError as e:
            logger.error("Could not start %s: %s", wrapper.name, e)
            activity_logger.log_activity(f"{title} could not be started", "ERROR")
            raise
        run = {"title": title, "details": details, "started": utc_now(), "ended": None, "code": None, "process": process}
        _RUNS.append(run)
    threading.Thread(target=_watch_run, args=(run,), daemon=True).start()
    activity_logger.log_activity(f"{title} started (PID: {process.pid})", "INFO")
    return run


def _launch_wrapper(script: str, args: list[str], *, title: str, details: str) -> tuple:
    """Start a run from this tab; returns _PIPELINE_OUTPUTS values."""
    try:
        run = _start_run(script, args, title=title, details=details)
    except OSError:
        return ("", "FAILED", "danger",
                html.P(f"{title} could not be started. Details are in the server log.", className="text-danger mb-0"))
    return _run_view(None if run else "Not started: wait until this run has ended.")


_RSS_TITLE = "RSS fetch"


def _rss_result(run: dict) -> tuple[str, str]:
    """Message and color for an RSS fetch that has ended."""
    text = "\n".join(_read_run_log(200))
    if "A pipeline job is active" in text:
        return "RSS fetch skipped: the pipeline is working and fetches the news itself.", "info"
    if run["code"]:
        return "The RSS fetch failed. Its output is under Agent Control.", "danger"
    found = re.search(r"RSS Fetch: (\d+) new articles", text)
    return f"RSS fetch finished: {found[1]} new articles." if found else "RSS fetch finished.", "success"


def _backfill_args(phases, batch_size) -> list[str]:
    """Arguments that limit the backfill script to ``phases``."""
    return ["--batch-size", str(_coerce_batch_size(batch_size)),
            *(f"--skip-{phase}" for phase in BACKFILL_PHASES if phase not in phases)]
