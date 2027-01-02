"""Control tab: state of the continuous pipeline, and processes in a terminal."""

import json
import logging
import platform
import re
import shlex
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from src.models.database import SessionLocal
from src.models.system_logs import SystemLog
from src.utils.file_tail import tail_lines
from src.utils.pipeline_control import clear_pause
from src.utils.pipeline_lock import PipelineLock, is_pipeline_locked

logger = logging.getLogger(__name__)


# Get project root
PROJECT_ROOT = Path(__file__).resolve().parents[4]


# Detect platform
IS_WINDOWS = platform.system() == 'Windows'


IS_LINUX = platform.system() == 'Linux'


IS_MAC = platform.system() == 'Darwin'


_CONTINUOUS_PIPELINE_SCRIPT = "scripts/run_continuous_pipeline.py"


_PIPELINE_ACTIVITY_WINDOW_SECONDS = 900


_PIPELINE_LOG_FILES = (
    Path("logs/pipeline_activity.log"),
    Path("logs/dashboard.log"),
)


def _find_continuous_pipeline():
    """Find the worker running this checkout's continuous pipeline script."""
    try:
        import psutil
    except ImportError:
        return None

    script = (PROJECT_ROOT / _CONTINUOUS_PIPELINE_SCRIPT).resolve()
    for proc in psutil.process_iter():
        try:
            argv = proc.cmdline()
            if not argv or not Path(argv[0]).name.lower().startswith("python"):
                continue
            args = argv[1:]
            if args[:1] == ["-u"]:
                args = args[1:]
            if not args or Path(args[0]).name != script.name:
                continue
            candidate = Path(args[0])
            if not candidate.is_absolute():
                candidate = Path(proc.cwd()) / candidate
            if candidate.resolve() == script:
                return proc
        except (psutil.Error, OSError, RuntimeError):
            continue
    return None


_LOG_TIMESTAMP_RE = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]")


def _has_recent_pipeline_activity(window_seconds: int = _PIPELINE_ACTIVITY_WINDOW_SECONDS) -> bool:
    """Infer pipeline activity from the shared DB log stream."""
    cutoff = datetime.now(UTC) - timedelta(seconds=window_seconds)
    activity_signals = (
        "Continuous Pipeline Mode STARTED",
        "Starting Pipeline Iteration #",
        "All articles fully processed, waiting",
        "Pipeline console started",
    )
    stop_signals = (
        "Continuous Pipeline STOPPED",
        "Pipeline stopped by user",
    )

    try:
        with SessionLocal() as db:
            entries = db.scalars(
                select(SystemLog)
                .where(
                    SystemLog.timestamp >= cutoff,
                    SystemLog.source.in_(["pipeline", "control"]),
                )
                .order_by(SystemLog.timestamp.desc())
                .limit(50)
            ).all()
    except Exception:
        entries = []

    for entry in entries:
        message = entry.message or ""
        if message.startswith(stop_signals):
            return False
        if message.startswith(activity_signals):
            return True

    for log_path in _PIPELINE_LOG_FILES:
        if not log_path.exists():
            continue
        try:
            lines = tail_lines(log_path, 120)
        except OSError:
            continue

        for line in reversed(lines):
            if not line.strip():
                continue
            # Without an age limit a killed pipeline counted as running forever
            stamp = _LOG_TIMESTAMP_RE.match(line)
            if stamp is None:
                continue
            if datetime.fromisoformat(stamp.group(1)).astimezone(UTC) < cutoff:
                break
            message = line[stamp.end():].partition(": ")[2]
            if message.startswith(stop_signals):
                return False
            if message.startswith(activity_signals):
                return True
    return False


def _resolve_continuous_pipeline_state():
    """Reconstruct pipeline state from server-side runtime signals."""
    process = _find_continuous_pipeline()
    if process is not None:
        return {"running": True, "pid": process.pid}

    # The worker holds this lock for its whole life, in any container. Its log
    # goes quiet while it waits for the next iteration.
    try:
        return {"running": is_pipeline_locked(PipelineLock.CONTINUOUS), "pid": None}
    except Exception as exc:
        logger.debug("Could not read the pipeline lock (%s)", type(exc).__name__)

    if _has_recent_pipeline_activity():
        return {"running": True, "pid": None}

    return {"running": False, "pid": None}


# How long a click may take to have an effect: a start until the worker holds its
# lock, a stop until the current step is done.
_START_SECONDS = 30


_STOP_SECONDS = 900


def _requested_state(running: bool) -> dict:
    """What a click asked for; the real state follows some time later."""
    return {"running": running, "at": time.time()}


def _is_changing(requested: dict | None, running: bool) -> bool:
    """Whether the pipeline has not yet reached the state the user asked for."""
    if not requested or "at" not in requested or requested["running"] == running:
        return False
    return time.time() - requested["at"] < (_START_SECONDS if requested["running"] else _STOP_SECONDS)


def _request_continuous_pipeline_stop():
    """Send a cross-process stop request through the shared log table."""
    with SessionLocal.begin() as db:
        clear_pause(db)  # the next start must not come up paused
        db.add(SystemLog(
            message="STOP_REQUEST",
            level="WARNING",
            source="control",
            component="continuous_pipeline",
        ))


# Wrapper arguments are built from GUI state, and GUI state is attacker-controlled:
# Dash callbacks are plain HTTP endpoints, so a client can put anything in a
# State value. Every argument must therefore survive this allowlist before it
# reaches a terminal emulator, several of which need a shell string.
_SAFE_ARG_RE = re.compile(r"^[A-Za-z0-9_.:=/@+-]+$")


def _coerce_batch_size(value, default: int = 50, minimum: int = 1, maximum: int = 10000) -> int:
    """Clamp a GUI-supplied batch size to a sane integer, falling back to a default."""
    try:
        parsed = int(value)
    except (OverflowError, TypeError, ValueError):
        return default
    return max(minimum, min(parsed, maximum))


def _validate_args(args):
    """Return args as a list, rejecting anything with shell-significant characters."""
    validated = []
    for arg in args or []:
        arg = str(arg)
        if not _SAFE_ARG_RE.fullmatch(arg):
            raise ValueError(f"Refusing to pass unsafe command argument: {arg!r}")
        validated.append(arg)
    return validated


def open_terminal_with_command(script_path, args=None, title="TradeMeUp"):
    """Open a new terminal window and run a command (cross-platform).

    ``args`` is a list of argument strings. It is validated against an allowlist
    and quoted for the target shell; never interpolate raw user input here.
    """
    script_path = Path(script_path).resolve()
    args = _validate_args(args)

    if IS_WINDOWS:
        # Batch files require cmd.exe. Keep checkout path characters out of
        # its command string by using a validated path relative to the cwd.
        relative = script_path.relative_to(PROJECT_ROOT.resolve())
        _validate_args(relative.parts)
        return subprocess.Popen(
            ["cmd.exe", "/d", "/c", str(relative), *args],
            cwd=PROJECT_ROOT,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )

    elif IS_LINUX:
        # Linux: try different terminal emulators
        terminals = [
            ['gnome-terminal', '--'],
            ['xterm', '-hold', '-e'],
            ['konsole', '--hold', '-e'],
            ['xfce4-terminal', '--hold', '--execute'],
        ]

        for term in terminals:
            try:
                if shutil.which(term[0]):
                    return subprocess.Popen([*term, str(script_path), *args], cwd=PROJECT_ROOT)
            except (FileNotFoundError, subprocess.SubprocessError):
                continue

        # Fallback: run in background without terminal
        logger.warning("No terminal emulator found, running in background")
        proc = subprocess.Popen([str(script_path), *args], cwd=str(Path.cwd()))
        return proc

    elif IS_MAC:
        # macOS: use Terminal.app. The inner command is a shell string embedded in
        # an AppleScript string literal, so quote for both layers.
        inner = " ".join(shlex.quote(part) for part in [str(script_path), *args])
        command = f"cd {shlex.quote(str(Path.cwd()))} && {inner}"
        script = f'tell application "Terminal" to do script {json.dumps(command, ensure_ascii=False)}'
        proc = subprocess.Popen(['osascript', '-e', script], cwd=str(Path.cwd()))
        return proc

    else:
        raise OSError(f"Unsupported platform: {platform.system()}")
