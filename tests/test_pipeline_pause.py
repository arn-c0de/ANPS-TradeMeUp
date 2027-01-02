"""Pausing the continuous pipeline from the GUI."""
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from scripts import run_continuous_pipeline as module
from src.models.database import get_scoped_session, utc_now
from src.models.system_logs import SystemLog
from src.utils import pipeline_control
from src.utils.log_retention import prune_system_logs
from src.utils.pipeline_lock import PipelineLock, is_pipeline_locked, try_pipeline_lock


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(module.activity_logger, "log_activity", lambda *_: None)
    monkeypatch.setattr(module, "verify_pipeline_lock", lambda *_: None)
    return module.ContinuousPipeline(check_interval=10)


def test_pause_ends_the_iteration_before_the_next_phase(monkeypatch, worker):
    answers = iter([False, True])
    monkeypatch.setattr(module, "is_pipeline_paused", lambda: next(answers))
    phases = []
    monkeypatch.setattr(worker, "_run_phase", phases.append)
    worker._run_pipeline_iteration(None, None)
    assert phases == [module.PHASES[0]]


def test_a_failing_phase_does_not_block_the_others(monkeypatch, worker):
    monkeypatch.setattr(module, "is_pipeline_paused", lambda: False)
    worker.db = SimpleNamespace(rollback=lambda: rollbacks.append(1), close=lambda: None)
    phases, rollbacks = [], []

    def run(phase):
        phases.append(phase)
        if phase.name == "Content Analysis":
            raise ValueError("bad value\n[SQL: INSERT ...]")

    monkeypatch.setattr(worker, "_run_phase", run)
    with pytest.raises(module.PhasesFailedError) as error:
        worker._run_pipeline_iteration(None, None)
    assert phases == list(module.PHASES)
    assert str(error.value) == "Content Analysis: bad value"
    assert rollbacks == [1]


def test_a_phase_with_an_interval_waits_after_a_success_only(monkeypatch, worker):
    monkeypatch.setattr(worker, "_check_for_external_stop", lambda: None)
    monkeypatch.setattr(module.activity_logger, "log_phase", lambda *_: None)
    runs = []

    def work():
        runs.append(1)
        if len(runs) == 1:
            raise ValueError

    monkeypatch.setattr(worker, "_auto_process_predictions", work)
    phase = module.PipelinePhase(1, "Hourly", handler="_auto_process_predictions",
                                 optional=True, min_interval=3600)
    for _ in range(3):
        worker._run_phase(phase)
    assert len(runs) == 2


def test_new_predictions_are_caught_up_after_a_long_gap(monkeypatch, worker):
    from src.services import auto_prediction_processor

    windows = []
    monkeypatch.setattr(
        auto_prediction_processor.auto_processor, "process_new_predictions",
        lambda db, lookback_minutes: windows.append(lookback_minutes) or {"total_found": 0})
    clock = iter([1000.0, 1000.0 + 90 * 60, 1000.0 + 91 * 60])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(clock))
    for _ in range(3):
        worker._auto_process_predictions()
    # After a start everything of the last day, then the time since the run before
    assert windows == [module.FIRST_LOOKBACK_MINUTES, 91 + module.LOOKBACK_SLACK_MINUTES,
                       2 + module.LOOKBACK_SLACK_MINUTES]


def test_a_failed_run_leaves_the_window_for_new_predictions_open(monkeypatch, worker):
    from src.services import auto_prediction_processor

    def fail(db, lookback_minutes):
        raise OSError

    monkeypatch.setattr(auto_prediction_processor.auto_processor, "process_new_predictions", fail)
    with pytest.raises(OSError):
        worker._auto_process_predictions()
    assert worker._last_auto_process is None


def test_ended_horizons_are_looked_for_once_an_hour():
    phase = next(phase for phase in module.PHASES if phase.handler == "_resolve_horizon_outcomes")
    assert phase.min_interval == module.RESOLVE_INTERVAL_SECONDS


def test_batch_sizes_are_logged_only_when_they_change(worker, caplog):
    worker.batch_sizes = dict(module.MAX_BATCH_SIZES)
    with caplog.at_level("INFO", logger=module.logger.name):
        worker._adjust_batch_sizes(1)
        assert not caplog.records
        worker._adjust_batch_sizes(module.SLOWDOWN_SECONDS + 1)
        assert "Reduced batch sizes" in caplog.text


def test_a_phase_is_one_line_in_the_log(monkeypatch, tmp_path):
    from src.utils.activity_logger import ActivityLogger

    log = ActivityLogger(str(tmp_path))
    rows = []
    monkeypatch.setattr(log, "_write_to_db", lambda *row: rows.append(row))
    log.log_phase(3, "Content Analysis")
    assert [row[3] for row in rows] == [">> PHASE 3: Content Analysis"]
    assert len(log.activity_log.read_text(encoding="utf-8").splitlines()) == 1


def test_the_worker_counts_its_backlog_like_the_control_tab():
    assert set(module.BACKLOG_STAGES.values()) <= set(module.COUNT_PENDING)


def test_a_lost_lock_ends_the_iteration(monkeypatch, worker):
    monkeypatch.setattr(module, "is_pipeline_paused", lambda: False)

    def lost(_):
        raise module.PipelineLockLostError

    monkeypatch.setattr(module, "verify_pipeline_lock", lost)
    monkeypatch.setattr(worker, "_run_phase", lambda _: pytest.fail("ran without the lock"))
    with pytest.raises(module.PipelineLockLostError):
        worker._run_pipeline_iteration(None, None)


def test_pause_state_is_kept_when_the_database_fails(monkeypatch, worker):
    monkeypatch.setattr(module, "is_pipeline_paused", lambda: True)
    assert worker._is_paused()

    def fail():
        raise OSError

    monkeypatch.setattr(module, "is_pipeline_paused", fail)
    assert worker._is_paused()


def test_paused_worker_starts_no_iteration_and_can_be_stopped(monkeypatch, worker):
    monkeypatch.setattr(module, "is_pipeline_paused", lambda: True)
    monkeypatch.setattr(worker, "_stop_requested_via_db", lambda: False)
    monkeypatch.setattr(worker, "_run_locked_iteration", lambda *_: pytest.fail("ran while paused"))

    def sleep(seconds):
        assert seconds == module.PAUSE_CHECK_SECONDS
        raise KeyboardInterrupt

    monkeypatch.setattr(worker, "_sleep_with_stop_check", sleep)
    with pytest.raises(KeyboardInterrupt):
        worker._run_loop(SimpleNamespace())


@pytest.mark.requires_database
def test_pause_survives_log_pruning():
    was_paused = pipeline_control.is_pipeline_paused()
    try:
        pipeline_control.set_pipeline_paused(True)
        with get_scoped_session() as db:
            row = db.scalar(select(SystemLog).where(
                SystemLog.component == pipeline_control.PAUSE_COMPONENT))
            row.timestamp = utc_now() - timedelta(days=30)
        prune_system_logs()
        assert pipeline_control.is_pipeline_paused()
        pipeline_control.set_pipeline_paused(False)
        assert not pipeline_control.is_pipeline_paused()
    finally:
        pipeline_control.set_pipeline_paused(was_paused)


@pytest.mark.requires_database
def test_lock_state_is_visible_without_taking_the_lock():
    with try_pipeline_lock(PipelineLock.CONTINUOUS) as held:
        assert held is not None
        assert is_pipeline_locked(PipelineLock.CONTINUOUS)
        assert not is_pipeline_locked(PipelineLock.WORK)
    # The server frees the lock only once it has noticed the closed connection
    deadline = time.monotonic() + 5
    while is_pipeline_locked(PipelineLock.CONTINUOUS) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not is_pipeline_locked(PipelineLock.CONTINUOUS)
