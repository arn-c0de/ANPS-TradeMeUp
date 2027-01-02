"""Backtest jobs of the dashboard: checked arguments, background processes, readable results."""
import json
import time

import pytest

from src.gui.tabs import backtest as tab
from src.services import backtest_jobs as jobs


@pytest.fixture
def script(tmp_path, monkeypatch):
    """Replace the command line tool by a script with the given body."""
    monkeypatch.setattr(jobs, "JOB_DIR", tmp_path / "jobs")

    def use(body):
        path = tmp_path / "tool.py"
        path.write_text("import json, sys, time\n" + body)
        monkeypatch.setattr(jobs, "SCRIPT", path)

    yield use
    for kind in (jobs.DATA, jobs.TEST):
        jobs.stop(kind)


def wait_for(job, condition):
    for _ in range(200):
        current = jobs.get(job["id"])
        if condition(current):
            return current
        time.sleep(0.05)
    raise AssertionError(current)


def text_of(component) -> str:
    return json.dumps(component.to_plotly_json(), default=lambda c: c.to_plotly_json())


def test_arguments_include_the_last_day():
    assert jobs.build_arguments("fetch", "2026-10-01", "2026-10-31")[:3] == [
        "fetch", "--from=2026-10-01", "--to=2026-11-01"]
    assert jobs.build_arguments("run") == ["run", "--horizon=1d"]
    assert jobs.build_arguments("run", exact_time=True) == ["run", "--horizon=1d", "--exact-time"]
    assert jobs.build_arguments("verify", values={"threshold": "0.5"}, exact_time=True) == [
        "verify", "--set=threshold=0.5", "--exact-time",
    ]
    assert jobs.build_arguments("tune", horizon="5d", values={"threshold": "0.3 0.4; 0.5"}) == [
        "tune", "--grid=threshold=0.3,0.4,0.5", "--horizon=5d"]
    # The holdout has its own period
    assert jobs.build_arguments("verify", "2026-10-01", "2026-10-31", values={"threshold": "0.5"}) == [
        "verify", "--set=threshold=0.5"]


@pytest.mark.parametrize("command, period, options", [
    ("drop", (None, None), {}),
    ("fetch", (None, None), {}),
    ("fetch", ("2026-01-01", "2026-12-31"), {}),
    ("fetch", ("2026-10-31", "2026-10-01"), {}),
    ("fetch", ("--help", "2026-10-01"), {}),
    ("analyze", (None, None), {"max_tokens": None}),
    ("analyze", (None, None), {"max_tokens": 10**9}),
    ("run", (None, None), {"horizon": "9d"}),
    ("run", (None, None), {"values": {"threshold": "0.3, 0.4"}}),
    ("run", (None, None), {"values": {"threshold": ""}}),
    ("run", (None, None), {"values": {"password": "1"}}),
    ("tune", (None, None), {"values": {"threshold": "0.3"}}),
    ("tune", (None, None), {"values": {"threshold": ",".join(["0.5"] * 501)}}),
    ("verify", (None, None), {}),
])
def test_bad_input_starts_nothing(command, period, options):
    with pytest.raises(jobs.JobError):
        jobs.build_arguments(command, *period, **options)


def test_a_job_runs_in_the_background_and_keeps_its_result(script):
    script("print(json.dumps({'arguments': sys.argv[1:]}))")
    job = jobs.start("run")
    done = wait_for(job, lambda current: current["state"] != "running")
    assert done["state"] == "done" and done["result"]["arguments"] == ["--json", "run", "--horizon=1d"]
    assert [test["id"] for test in jobs.finished_tests()] == [job["id"]]


def test_progress_is_shown_and_a_second_job_has_to_wait(script):
    script("print('2026-01-01 10:00:00,0 - backtest - INFO - Analysis: 20 articles, 50000 tokens',"
           " file=sys.stderr, flush=True)\ntime.sleep(30)")
    job = jobs.start("analyze", max_tokens=200_000)
    running = wait_for(job, lambda current: current.get("progress"))
    assert running["share"] == 0.25
    assert "20 articles" in text_of(tab.render_job(running))
    with pytest.raises(jobs.JobError, match="still running"):
        jobs.start("prices")
    assert jobs.stop(jobs.DATA)
    assert wait_for(job, lambda current: current["state"] != "running")["state"] == "stopped"


def test_a_failure_names_the_reason_only(script):
    script("print('Traceback with details', file=sys.stderr)\n"
           "print('error: the database is not reachable (password=fixture-old)', file=sys.stderr)\nsys.exit(2)")
    failed = wait_for(jobs.start("prices"), lambda current: current["state"] != "running")
    assert failed["state"] == "failed"
    assert failed["error"].startswith("the database is not reachable")
    assert "[REDACTED]" in failed["error"] and "fixture-old" not in failed["error"]
    with pytest.raises(jobs.JobError, match="not reachable"):
        jobs.data_status()


def test_a_job_does_not_start_if_its_metadata_cannot_be_saved(script, monkeypatch):
    def failed_save(_job):
        raise OSError("fixture disk error")

    def unexpected_start(*args, **kwargs):
        pytest.fail("worker started before metadata was saved")

    monkeypatch.setattr(jobs, "_save", failed_save)
    monkeypatch.setattr(jobs.subprocess, "Popen", unexpected_start)
    with pytest.raises(jobs.JobError, match="could not be started"):
        jobs.start("prices")
    assert not list(jobs.JOB_DIR.iterdir())


def test_a_restart_of_the_dashboard_leaves_an_interrupted_job(script):
    script("")
    jobs.JOB_DIR.mkdir()
    job = {"id": "20260101-100000-000000", "command": "fetch", "kind": "data", "state": "running",
           "arguments": ["fetch", "--from=2026-01-01", "--to=2026-01-05"], "started": "2026-01-01T10:00:00+00:00"}
    jobs._save(job)
    assert jobs.latest(jobs.DATA)["state"] == "interrupted"
    assert "interrupted" in text_of(tab.render_job(jobs.latest(jobs.DATA)))


@pytest.mark.parametrize("job_id", [None, 5, "", "../../secret", "20260101-100000-000000/../x"])
def test_ids_from_the_browser_cannot_leave_the_folder(job_id):
    assert jobs.get(job_id) is None


CARD = {"trades": 120, "days": 25, "hit_rate": 0.53, "always_up": 0.55, "net_bps": 24.0,
        "net_bps_low": -23.0, "net_bps_high": 83.0, "verdict": "no evidence of an edge"}
EMPTY = {"trades": 0, "days": 0, "verdict": "no data"}


def test_results_are_readable():
    run = {"parameters": {"threshold": 0.5}, "period": ["2026-10-01", "2026-10-31"], "left_out": {"no prices": 1},
           "horizon": "1d", "horizons": {"1d": CARD, "20d": EMPTY},
           "by_day": [{"day": "2026-10-01", "trades": 3, "net_bps": -12.0}],
           "by_event_type": {"m_and_a": {"trades": 3, "hit_rate": 0.3, "net_bps": -12.0}}}
    shown = text_of(tab.render_result({"id": "x", "kind": "test", "command": "run", "result": run}))
    assert "+0.24%" in shown and "no evidence of an edge" in shown and "1 no prices" in shown
    timed = dict(run, exact_time=True, publication_timing={"timestamp": 120},
                 left_out={"publication time unavailable": 8})
    shown = text_of(tab.render_result({"id": "x", "kind": "test", "command": "run", "result": timed}))
    assert "120 source time" in shown and "Excluded for missing source time: 8" in shown

    tune = {"combinations": 4, "horizon": "1d", "live": CARD, "recommended": None,
            "results": [{"parameters": {"threshold": 0.5}, "thirds_better": 2, **CARD}]}
    shown = text_of(tab.render_result({"id": "x", "kind": "test", "command": "tune", "result": tune}))
    assert "Keep the live parameters" in shown and "bt-adopt" not in shown
    tune["recommended"] = {"threshold": 0.5}
    assert "bt-adopt" in text_of(tab.render_result({"id": "x", "kind": "test", "command": "tune", "result": tune}))

    verify = {"parameters": {"threshold": 0.5}, "holdout_from": "2026-12-03", "earlier_holdout_checks": 2,
              "horizons": {"1d": {"live": CARD, "changed": EMPTY, "verdict": "too little data"}}}
    assert "already checked 2 times" in text_of(
        tab.render_result({"id": "x", "kind": "test", "command": "verify", "result": verify}))


def test_entered_values_survive_another_parameter():
    shown = text_of(tab.parameter_inputs(["threshold", "min_confidence", "gone"], {"threshold": "0.3, 0.4"}))
    assert "0.3, 0.4" in shown and "Minimum confidence" in shown and "gone" not in shown


def _store(number, state="done", **changes):
    """A test of the time before results had a version."""
    job = {"id": f"20260101-10000{number}-000000", "command": "run", "kind": "test", "state": state,
           "arguments": ["run", "--horizon=1d"], "started": "2026-01-01T10:00:00+00:00", **changes}
    jobs._save(job)
    jobs._path(job["id"], "out").write_text("{}")
    return job


def test_outdated_tests_are_repeated_once_one_after_the_other(script):
    script("print(json.dumps({'arguments': sys.argv[2:]}))")
    jobs.JOB_DIR.mkdir()
    five = ["run", "--horizon=5d"]
    _store(1)
    newest = _store(2)  # the same test again
    _store(3, arguments=five)
    _store(4, command="verify", arguments=["verify", "--set=threshold=0.5"])
    _store(5, state="failed", arguments=["run", "--horizon=20d"])
    assert [job["arguments"] for job in jobs.outdated_tests()] == [five, newest["arguments"]]
    assert "outdated" in tab._history_option(newest)["label"]

    jobs.repeat()
    for _ in range(200):
        if not jobs.waiting() and not jobs._running_ids():
            break
        time.sleep(0.05)
    repeated = [job for job in jobs.finished_tests() if not jobs.is_outdated(job)]
    assert [job["result"]["arguments"] for job in repeated] == [newest["arguments"], five]
    assert jobs.outdated_tests() == [] and len(jobs.finished_tests()) == 6  # the old ones stay
    assert "outdated" not in tab._history_option(repeated[0])["label"]
    with pytest.raises(jobs.JobError, match="no test to repeat"):
        jobs.repeat()
    with pytest.raises(jobs.JobError, match="no test to repeat"):
        jobs.repeat("20260101-100004-000000")  # a final check


def test_stopping_ends_the_repetition(script):
    script("time.sleep(30)")
    jobs.JOB_DIR.mkdir()
    _store(1)
    _store(2, arguments=["run", "--horizon=5d"])
    job = jobs.repeat()
    assert jobs.waiting() == 1 and "1 more to repeat" in text_of(tab.render_job(jobs.get(job["id"])))
    jobs.stop(jobs.TEST)
    assert wait_for(job, lambda current: current["state"] != "running")["state"] == "stopped"
    assert jobs.waiting() == 0 and not jobs._running_ids()


@pytest.mark.parametrize("command, outdated, buttons", [("run", 1, 1), ("run", 3, 2), ("verify", 3, 0)])
def test_an_outdated_result_says_so(command, outdated, buttons):
    job = {"id": "x", "kind": "test", "command": command}
    assert text_of(tab._outdated_note(job, outdated)).count("bt-repeat") == buttons
    assert tab._outdated_note({**job, "calculation": jobs.CALCULATION_VERSION}, outdated) is None
