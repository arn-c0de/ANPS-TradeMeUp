"""Dashboard tab: server logs."""

import re
from datetime import datetime
from pathlib import Path

from dash import html
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.gui.utils.icons import strip_emoji
from src.gui.utils.time_format import local_time
from src.models.database import engine
from src.utils.file_tail import iter_lines_reversed
from src.utils.redact import redact_text

_SERVER_LOG_CARD_LIMIT = 120


_SERVER_LOG_MODAL_LIMIT = 500


_FLAT_LOG_FILES = (
    Path("logs/pipeline_activity.log"),
    Path("logs/dashboard.log"),
)


_FLAT_LOG_PATTERN = re.compile(
    r"^\[(?P<timestamp>[^\]]+)\]\s+(?P<level>[A-Z]+):\s*(?P<message>.*)$"
)


def _as_naive_datetime(value):
    if value is None:
        return datetime.min
    # Lines of the log files carry the local time without a zone
    return local_time(value).replace(tzinfo=None) if getattr(value, "tzinfo", None) else value


def _build_log_viewer(content_id: str, end_marker_id: str) -> html.Div:
    return html.Div([
        html.Pre(id=content_id, style={"whiteSpace": "pre-wrap", "wordBreak": "break-word", "font": "inherit"}),
        html.Div(id=end_marker_id, style={"height": "1px"}),
    ])


_CLIENTSCRIPT_SERVER_LOGS_SCROLL = """
function(cardLogs, modalLogs, modalOpen, liveEnabled) {
    window.serverLogFollowState = window.serverLogFollowState || {};

    const configs = [
        ['server-logs-scroll-container', 'server-logs-end-marker'],
        ['server-logs-modal-scroll-container', 'server-logs-modal-end-marker']
    ];

    function bindScroll(containerId) {
        const container = document.getElementById(containerId);
        if (!container || container.dataset.logFollowBound === '1') {
            return;
        }
        container.dataset.logFollowBound = '1';
        window.serverLogFollowState[containerId] = true;
        container.addEventListener('scroll', function() {
            const nearBottom = container.scrollTop + container.clientHeight >= container.scrollHeight - 80;
            window.serverLogFollowState[containerId] = nearBottom;
        });
    }

    configs.forEach(function(config) {
        bindScroll(config[0]);
    });

    if (!liveEnabled) {
        return '';
    }

    setTimeout(function() {
        configs.forEach(function(config) {
            const containerId = config[0];
            const container = document.getElementById(containerId);
            if (!container) {
                return;
            }
            if (containerId === 'server-logs-modal-scroll-container' && !modalOpen) {
                return;
            }
            const shouldFollow = window.serverLogFollowState[containerId] !== false;
            if (shouldFollow) {
                container.scrollTop = Math.max(container.scrollHeight - container.clientHeight, 0);
            }
        });
    }, 0);

    return '';
}
"""


def _get_server_log_lines(limit: int):
    """Get recent server log lines, including historical flat-file entries."""
    db_rows = []
    earliest_db_timestamp = None

    try:
        from src.models.system_logs import SystemLog

        with Session(engine) as db:
            db_rows = db.scalars(
                select(SystemLog)
                .order_by(SystemLog.timestamp.desc())
                .limit(limit)
            ).all()
        if db_rows:
            timestamps = [row.timestamp for row in db_rows if row.timestamp]
            if timestamps:
                earliest_db_timestamp = min(timestamps)
    except Exception:
        db_rows = []

    entries = []
    seen = set()

    for row in db_rows:
        timestamp = local_time(row.timestamp).strftime("%Y-%m-%d %H:%M:%S") if row.timestamp else ""
        level = (row.level or "INFO").ljust(7)
        source = (row.source or "system").ljust(12)
        component = f"[{row.component}] " if row.component else ""
        line = f"[{timestamp}] {level} {source} {component}{row.message}"
        key = ("db", timestamp, row.level or "INFO", row.source or "system", row.component or "", row.message or "")
        if key in seen:
            continue
        seen.add(key)
        entries.append((_as_naive_datetime(row.timestamp), line))

    # File entries only fill up what the database could not provide: they are all
    # older than the oldest row above. Read backwards, so a long history in the
    # file costs nothing.
    missing = limit - len(entries)
    for log_file in _FLAT_LOG_FILES:
        if missing <= 0 or not log_file.exists():
            continue
        file_entries = []
        try:
            for raw_line in iter_lines_reversed(log_file):
                line = raw_line.strip()
                match = _FLAT_LOG_PATTERN.match(line)
                if not match:
                    continue
                try:
                    parsed_ts = datetime.strptime(match.group("timestamp"), "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
                if earliest_db_timestamp and parsed_ts >= _as_naive_datetime(earliest_db_timestamp):
                    continue
                key = ("file", parsed_ts.isoformat(), match.group("level"), match.group("message"))
                if key in seen:
                    continue
                seen.add(key)
                file_entries.append((parsed_ts, line))
                if len(file_entries) >= missing:
                    break
        except OSError:
            continue
        entries.extend(reversed(file_entries))

    if not entries:
        return []

    entries.sort(key=lambda item: item[0])
    lines = [line for _, line in entries[-limit:]]
    return lines


def _format_server_logs(lines: list) -> str:
    if not lines:
        return "No logs yet. Start the pipeline or wait for activity...\n"
    return strip_emoji("\n".join(redact_text(line) for line in lines)) + "\n"


def get_server_logs(limit: int):
    """Get recent server logs as a formatted string."""
    return _format_server_logs(_get_server_log_lines(limit))
