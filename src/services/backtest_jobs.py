"""Backtest commands in the background, for the dashboard.

Every job is a process of its own that runs ``scripts/backtest.py``: the backtest
needs another database than the dashboard, and both ways give the same numbers.
Jobs live in ``logs/backtest/jobs``. One job of each kind may run at a time.
"""
import json
import logging
import re
import subprocess
import sys
import threading
from contextlib import ExitStack, suppress
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from src.services.backtest import CALCULATION_VERSION, expand_grid, parse_parameter
from src.strategies.catalog import testable
from src.utils.file_tail import tail_lines
from src.utils.local_files import open_local_file
from src.utils.redact import redact_text

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "scripts" / "backtest.py"
JOB_DIR = PROJECT_ROOT / "logs" / "backtest" / "jobs"

DATA, TEST, STRATEGIES, SIGNALS, PORTFOLIOS = "data", "test", "strategies", "signals", "portfolios"
KINDS = {"import": DATA, "fetch": DATA, "analyze": DATA, "prices": DATA,
         "run": TEST, "tune": TEST, "verify": TEST,
         "strategies": STRATEGIES, "signals": SIGNALS, "portfolios": PORTFOLIOS}
HORIZONS = ("1d", "5d", "20d")
MAX_FETCH_DAYS = 100  # about 25 minutes
MAX_TOKENS = 5_000_000
KEPT_JOBS = 100
STATUS_TIMEOUT = 60  # seconds
_JOB_BYTES = 64 * 1024
_RESULT_BYTES = 64 * 1024 * 1024

_SEPARATORS = re.compile(r"[\s;,]+")
_JOB_ID = re.compile(r"\d{8}-\d{6}-\d{6}")
_LOG_LINE = re.compile(r"^\S+ \S+ - (?P<name>\S+) - (?P<level>[A-Z]+) - (?P<message>.*)$")

_lock = threading.Lock()
_running: dict[str, tuple[subprocess.Popen, dict]] = {}  # kind -> process and its job
_waiting: list[list[str]] = []  # arguments of the tests to repeat, one after the other


class JobError(Exception):
    """A job that cannot start or has failed, with a message for the user."""


def build_arguments(command: str, start: str | None = None, end: str | None = None, *,
                    max_tokens=None, horizon: str = "1d", values: dict[str, str] | None = None,
                    only: list[str] | None = None, first_year: int | None = None,
                    last_year: int | None = None, exact_time: bool = False) -> list[str]:
    """Checked arguments of the command line tool. ``end`` is the last day included."""
    if command not in KINDS:
        raise JobError(f"unknown command {command!r}")
    if command == "portfolios":
        if (type(first_year) is not int or type(last_year) is not int
                or not 1 <= first_year <= last_year <= datetime.now(UTC).year):
            raise JobError("choose a valid first and final year")
        return [command, f"--start-year={first_year}", f"--year={last_year}"]
    try:
        first = date.fromisoformat(start[:10]) if start else None
        last = date.fromisoformat(end[:10]) if end else None
    except ValueError:
        raise JobError("the period is not a valid date") from None
    if first and last and last < first:
        raise JobError("the period ends before it begins")
    if command in ("import", "fetch") and not (first and last):
        raise JobError("choose a period first")
    if command == "fetch" and (last - first).days >= MAX_FETCH_DAYS:
        raise JobError(f"fetch at most {MAX_FETCH_DAYS} days at a time")

    arguments = [command]
    if command not in ("prices", "verify"):
        arguments += [f"--from={first}"] if first else []
        arguments += [f"--to={last + timedelta(days=1)}"] if last else []
    if command == "fetch":
        arguments.append("--max-articles=10000")
    if command == "analyze":
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 0 < max_tokens <= MAX_TOKENS:
            raise JobError(f"the token budget has to be between 1 and {MAX_TOKENS:,}")
        arguments.append(f"--max-tokens={max_tokens}")
    if KINDS[command] == TEST:
        arguments += _test_arguments(command, horizon, values or {})
        if exact_time:
            arguments.append("--exact-time")
    if command == "strategies":
        if horizon not in HORIZONS:
            raise JobError("unknown horizon")
        if not set(only or ()) <= set(testable()):
            raise JobError("unknown strategy")
        arguments += [f"--horizon={horizon}", *([f"--only={','.join(only)}"] if only else [])]
    return arguments


def _test_arguments(command: str, horizon: str, values: dict[str, str]) -> list[str]:
    if horizon not in HORIZONS:
        raise JobError("unknown horizon")
    try:
        grid = dict(parse_parameter(f"{name}={_SEPARATORS.sub(',', str(text or '').strip())}")
                    for name, text in values.items())
        if command == "tune":
            expand_grid(grid)
    except ValueError as error:
        raise JobError(str(error)) from None
    several = [name for name, options in grid.items() if len(options) > 1]
    if command == "tune" and not several:
        raise JobError("enter several values for at least one parameter, such as 0.3, 0.4, 0.5")
    if command != "tune" and several:
        raise JobError(f"{several[0]} has several values - enter one, or compare them")
    if command == "verify" and not grid:
        raise JobError("choose the parameters to check first")
    option = "--grid" if command == "tune" else "--set"
    arguments = [f"{option}={name}={','.join(f'{value:g}' for value in options)}"
                 for name, options in grid.items()]
    return arguments if command == "verify" else [*arguments, f"--horizon={horizon}"]


def start(command: str, *args, **options) -> dict:
    """Run a command in the background and return its job."""
    arguments = build_arguments(command, *args, **options)
    with _lock:
        return _launch(arguments)


def _launch(arguments: list[str]) -> dict:
    """Start the process of a job. The caller holds the lock."""
    command, kind = arguments[0], KINDS[arguments[0]]
    if kind in _running:
        raise JobError("another job of this kind is still running")
    JOB_DIR.mkdir(parents=True, exist_ok=True)
    _forget_old_jobs()
    now = datetime.now(UTC)
    job = {"id": f"{now:%Y%m%d-%H%M%S-%f}", "command": command, "kind": kind, "arguments": arguments,
           "state": "running", "started": now.isoformat(), "calculation": CALCULATION_VERSION}
    created = []
    try:
        _save(job)
        created.append(_path(job["id"], "json"))
        with ExitStack() as handles:
            out_path, log_path = (_path(job["id"], suffix) for suffix in ("out", "log"))
            out = handles.enter_context(open(out_path, "x", opener=open_local_file))
            created.append(out_path)
            log = handles.enter_context(open(log_path, "x", opener=open_local_file))
            created.append(log_path)
            process = subprocess.Popen(
                [sys.executable, str(SCRIPT), "--json", *arguments],
                cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=log,
            )
    except OSError as error:
        for path in created:
            with suppress(OSError):
                path.unlink(missing_ok=True)
        raise JobError(f"the job could not be started ({type(error).__name__})") from None
    _running[kind] = (process, job)
    threading.Thread(target=_wait, args=(kind, process, job), name=f"backtest-{kind}", daemon=True).start()
    return job


def _wait(kind: str, process: subprocess.Popen, job: dict) -> None:
    code = process.wait()
    with _lock:
        stopped = job.get("stopping")
        finished = {**job, "state": "done" if code == 0 else "stopped" if stopped else "failed",
                    "finished": datetime.now(UTC).isoformat()}
        finished.pop("stopping", None)
        try:
            _save(finished)
        except OSError as error:
            logger.warning("The result of a backtest job could not be saved (%s)", type(error).__name__)
        _running.pop(kind, None)
        if kind == TEST and _waiting:
            try:
                _launch(_waiting[0])
                del _waiting[0]
            except JobError as error:
                logger.warning("The outdated tests are not repeated: %s", error)
                _waiting.clear()


def is_outdated(job: dict) -> bool:
    """Whether the result of a test comes from an earlier version of the calculation."""
    return job["kind"] in (TEST, STRATEGIES) and job.get("calculation") != CALCULATION_VERSION


def _can_repeat(job: dict) -> bool:
    """A final check is not repeated: it looks at other days by now, and every look makes it weaker."""
    return job["command"] in ("run", "tune") and job["arguments"][:1] == [job["command"]]


def outdated_tests() -> list[dict]:
    """Outdated tests worth repeating, newest first: each once, and none that was repeated already."""
    found, known = [], []
    for job_id in _job_ids():
        try:
            job = _read_job(job_id)
        except (OSError, ValueError, RecursionError):
            continue
        if job["kind"] != TEST or job["state"] != "done" or not _can_repeat(job) or job["arguments"] in known:
            continue
        known.append(job["arguments"])  # the newest one with these arguments decides
        if is_outdated(job):
            found.append(job)
    return found


def repeat(job_id: str | None = None) -> dict:
    """Run a test again with its old arguments, or all outdated ones one after the other.

    The old results stay. Returns the first job.
    """
    if job_id is None:
        repeated = outdated_tests()
    else:
        job = get(job_id)
        repeated = [job] if job and _can_repeat(job) else []
    if not repeated:
        raise JobError("there is no test to repeat")
    with _lock:
        first = _launch(repeated[0]["arguments"])
        _waiting[:] = [job["arguments"] for job in repeated[1:]]
        return first


def waiting() -> int:
    """Number of tests that are repeated after the running one."""
    return len(_waiting)


def stop(kind: str) -> bool:
    """End the running job. What it has stored stays; it can be continued."""
    with _lock:
        if kind == TEST:
            _waiting.clear()
        if kind not in _running:
            return False
        process, job = _running[kind]
        job["stopping"] = True
        process.terminate()
        return True


def get(job_id: str | None) -> dict | None:
    """A job with its ``result``, or its ``error`` and ``progress``."""
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        return None
    try:
        job = _read_job(job_id)
        if job["state"] == "running" and job_id not in _running_ids():
            # It may have ended between the two looks.
            job = _read_job(job_id)
            if job["state"] == "running":
                job["state"] = "interrupted"  # the dashboard was restarted
    except (OSError, ValueError, RecursionError):
        return None
    if job["state"] == "done":
        try:
            job["result"] = _read_object(_path(job_id, "out"), _RESULT_BYTES)
        except (OSError, ValueError, RecursionError):
            job["state"], job["error"] = "failed", "the result cannot be read"
    else:
        job.update(_read_log(job))
    return job


def latest(kind: str) -> dict | None:
    return next((job for job in map(get, _job_ids()) if job and job["kind"] == kind), None)


def finished_tests(limit: int = 30, kind: str = TEST) -> list[dict]:
    """Tests with a result, newest first."""
    jobs = (job for job in map(get, _job_ids()) if job and job["kind"] == kind and job["state"] == "done")
    return [job for job, _ in zip(jobs, range(limit), strict=False)]


def data_status() -> dict:
    """What the backtest database holds."""
    try:
        done = subprocess.run([sys.executable, str(SCRIPT), "--json", "status"], cwd=PROJECT_ROOT,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=STATUS_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise JobError("the database did not answer in time") from None
    if done.returncode:
        raise JobError(_error_in(done.stderr))
    return json.loads(done.stdout)


def _path(job_id: str, kind: str) -> Path:
    return JOB_DIR / f"{job_id}.{kind}"


def _save(job: dict) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=JOB_DIR, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(job, file)
            file.close()
            temporary.replace(_path(job["id"], "json"))
        finally:
            temporary.unlink(missing_ok=True)


def _read_object(path: Path, limit: int) -> dict:
    with open(path, "rb", opener=open_local_file) as file:
        raw = file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("the backtest file exceeds the size limit")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("the backtest file must contain an object")
    return data


def _read_job(job_id: str) -> dict:
    job = _read_object(_path(job_id, "json"), _JOB_BYTES)
    if job.get("id") != job_id or not isinstance(job.get("state"), str):
        raise ValueError("invalid backtest job")
    return job


def _running_ids() -> set[str]:
    with _lock:
        return {job["id"] for _, job in _running.values()}


def _job_ids() -> list[str]:
    return sorted((path.stem for path in JOB_DIR.glob("*.json") if _JOB_ID.fullmatch(path.stem)), reverse=True)


def _forget_old_jobs() -> None:
    for job_id in _job_ids()[KEPT_JOBS:]:
        for kind in ("json", "out", "log"):
            _path(job_id, kind).unlink(missing_ok=True)


def _error_in(log: str) -> str:
    """The reason a command gave, without its technical log."""
    lines = [line for line in log.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("error: "):
            return redact_text(line.removeprefix("error: "))
        match = _LOG_LINE.match(line)
        if match and match["name"] == "backtest" and match["level"] == "ERROR":
            return redact_text(match["message"])
    return "the command ended without a message"


def _read_log(job: dict) -> dict:
    """Error of an ended job, or the last message and the share done of a running one."""
    try:
        lines = tail_lines(_path(job["id"], "log"), 400)
    except OSError:
        lines = []
    if job["state"] == "failed":
        return {"error": _error_in("\n".join(lines))}
    message = next((match["message"] for match in map(_LOG_LINE.match, reversed(lines))
                    if match and match["name"] == "backtest"), None)
    if not message:
        return {}
    options = dict(argument[2:].split("=", 1) for argument in job["arguments"]
                   if argument.startswith("--") and "=" in argument)
    share = None
    if job["command"] == "strategies" and (place := re.search(r"(\d+) of (\d+)$", message)):
        share = int(place[1]) / max(int(place[2]), 1) / 2 + (0.5 if message.startswith("Comparing") else 0)
    if job["command"] == "analyze" and (used := re.search(r"(\d+) tokens", message)):
        share = int(used[1]) / int(options["max-tokens"])
    elif job["command"] == "fetch" and (day := re.match(r"(\d{4}-\d\d-\d\d):", message)):
        first, end = (date.fromisoformat(options[name]) for name in ("from", "to"))
        share = ((date.fromisoformat(day[1]) - first).days + 1) / (end - first).days
    return {"progress": redact_text(message), "share": None if share is None else min(share, 1.0)}
