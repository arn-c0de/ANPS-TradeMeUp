"""Runs started from the Agent Control tab, with harmless scripts in place of the pipeline."""

import time
from itertools import count
from stat import S_IMODE

import pytest

from src.gui.tabs.control import layout, processes, runs
from src.utils.file_tail import tail_lines
from src.utils.local_files import open_local_file

pytestmark = pytest.mark.skipif(processes.IS_WINDOWS, reason="the scripts are shell scripts")


@pytest.fixture
def launch(tmp_path, monkeypatch):
    (tmp_path / "scripts").mkdir()
    monkeypatch.setattr(runs, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runs, "_RUN_LOG", tmp_path / "logs" / "run.log")
    runs._RUNS.clear()

    names = (f"demo{number}" for number in count())

    def start(body, *args, title="Demo"):
        # A file per run: the shell reads its script only after Popen has returned
        name = next(names)
        script = tmp_path / "scripts" / f"{name}.sh"
        script.write_text(f"#!/bin/sh\n{body}\n")
        script.chmod(0o700)
        return runs._launch_wrapper(name, list(args), title=title, details="test")

    yield start
    for run in runs._RUNS:
        if run["process"].poll() is None:
            run["process"].kill()
    runs._RUNS.clear()


def _wait_for_end():
    deadline = time.monotonic() + 5
    while runs._RUNS[-1]["code"] is None and time.monotonic() < deadline:
        time.sleep(0.01)


def test_a_finished_run_shows_its_output_and_result(launch):
    launch('echo "hello $1"', "--quick")
    _wait_for_end()
    log, label, color, _ = runs._run_view()
    assert "hello --quick" in log and (label, color) == ("COMPLETED", "success")
    assert "COMPLETED" in str(runs.get_recent_executions())


def test_a_failed_run_is_not_called_completed(launch):
    launch("echo PIPELINE COMPLETE; exit 3")
    _wait_for_end()
    _, label, _, status = runs._run_view()
    assert label == "FAILED" and "exit code 3" in str(status)


def test_a_second_run_waits_for_the_first(launch):
    assert launch("exec sleep 20", title="First")[1] == "RUNNING"
    _, label, _, status = launch("echo second", title="Second")
    assert label == "RUNNING" and "Not started" in str(status) and "First" in str(status)
    assert len(runs._RUNS) == 1


def test_a_missing_script_is_reported(launch):
    _, label, _, status = runs._launch_wrapper("missing", [], title="Demo", details="")
    assert label == "FAILED" and "could not be started" in str(status) and not runs._RUNS


def test_pipeline_output_restricts_existing_log_permissions(launch):
    runs._RUN_LOG.parent.mkdir()
    runs._RUN_LOG.write_text("old output")
    runs._RUN_LOG.chmod(0o644)

    launch("echo new output")
    _wait_for_end()
    assert S_IMODE(runs._RUN_LOG.stat().st_mode) == 0o600


@pytest.mark.parametrize("method", ["symlink_to", "hardlink_to"])
def test_linked_log_is_neither_read_nor_truncated(tmp_path, method):
    original, log = tmp_path / "source.txt", tmp_path / "output.log"
    original.write_text("local fixture")
    getattr(log, method)(original)

    with pytest.raises(OSError):
        open(log, "w", opener=open_local_file)
    with pytest.raises(OSError):
        tail_lines(log, 1)
    assert original.read_text() == "local fixture"


def test_a_single_agent_runs_only_its_phase():
    from scripts.backfill_all_agents import PHASES, build_parser

    assert set(runs.BACKFILL_PHASES) == {phase.key for phase in PHASES}
    for _, phase in layout._SINGLE_AGENTS.values():
        if phase:
            args = vars(build_parser().parse_args(runs._backfill_args([phase], 50)))
            assert [key for key in runs.BACKFILL_PHASES if not args[f"skip_{key}"]] == [phase]


@pytest.mark.parametrize("name", ["run_backfill_wrapper", "run_mvp_pipeline_wrapper", "run_rss_fetch_wrapper"])
def test_the_wrappers_pass_the_exit_code_on(name):
    script = (processes.PROJECT_ROOT / "scripts" / f"{name}.sh").read_text()
    assert script.rstrip().endswith('exit "$EXIT_CODE"')


def test_the_rss_fetch_reports_the_new_articles(launch):
    launch('echo "RSS Fetch: 12 new articles from 8 sources"')
    _wait_for_end()
    assert runs._rss_result(runs._RUNS[-1]) == ("RSS fetch finished: 12 new articles.", "success")

    launch("exit 1")
    _wait_for_end()
    assert runs._rss_result(runs._RUNS[-1])[1] == "danger"

    launch("echo 'A pipeline job is active. Skipping this RSS fetch.'; exit 1")
    _wait_for_end()
    assert "skipped" in runs._rss_result(runs._RUNS[-1])[0]


def test_a_click_shows_until_the_pipeline_follows(monkeypatch):
    started = processes._requested_state(True)
    assert processes._is_changing(started, running=False) and not processes._is_changing(started, running=True)
    monkeypatch.setattr(processes.time, "time", lambda: started["at"] + processes._START_SECONDS + 1)
    assert not processes._is_changing(started, running=False)  # the start failed
    assert not processes._is_changing({"running": False, "pid": None}, running=True)  # nobody clicked


def test_the_log_leaves_out_lines_without_a_message(launch):
    launch("""cat <<'END'
2027-01-02 03:27:52,244 - __main__ - INFO - =========================
[2027-01-02 03:27:52] INFO: -------------------------
[2027-01-02 03:27:52] INFO:

=====================
[2027-01-02 03:27:52] INFO: >> PHASE 7: Impact Scoring
value is a - b -- INFO
END""")
    _wait_for_end()
    assert runs._run_view()[0].splitlines() == [
        "[2027-01-02 03:27:52] INFO: >> PHASE 7: Impact Scoring", "value is a - b -- INFO"]
