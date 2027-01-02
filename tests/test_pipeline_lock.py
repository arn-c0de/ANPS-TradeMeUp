import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

from src.models.database import engine
from src.utils import pipeline_lock
from src.utils.pipeline_lock import (
    PipelineLock,
    PipelineLockLostError,
    exclusive_pipeline_work,
    try_pipeline_lock,
    verify_pipeline_lock,
)

pytestmark = pytest.mark.requires_database


def test_manual_work_is_exclusive_and_released_after_an_exception():
    with pytest.raises(ValueError, match="test failure"):
        with exclusive_pipeline_work() as work:
            verify_pipeline_lock(work)
            with pytest.raises(SystemExit, match="Another pipeline job"):
                with exclusive_pipeline_work():
                    pytest.fail("A second job acquired the processing lock")
            raise ValueError("test failure")

    with pytest.raises(PipelineLockLostError):
        verify_pipeline_lock(work)
    with exclusive_pipeline_work() as next_work:
        verify_pipeline_lock(next_work)


def test_continuous_worker_skips_busy_database_and_releases_work_before_sleep(monkeypatch):
    from scripts import run_continuous_pipeline as module

    monkeypatch.setattr(module.activity_logger, "log_activity", lambda *_: None)
    worker = module.ContinuousPipeline()
    monkeypatch.setattr(worker, "_stop_requested_via_db", lambda: False)
    iterations = []
    sleeps = []

    def run_iteration(iteration, singleton, work):
        verify_pipeline_lock(singleton)
        verify_pipeline_lock(work)
        iterations.append(iteration)
        with try_pipeline_lock(PipelineLock.WORK) as conflicting_work:
            assert conflicting_work is None
        return {}

    def sleep(seconds):
        sleeps.append(seconds)
        with try_pipeline_lock(PipelineLock.CONTINUOUS) as competing_worker:
            assert competing_worker is None
        if len(sleeps) == 1:
            manual_work.invalidate()
        else:
            with exclusive_pipeline_work():
                pass
            raise KeyboardInterrupt

    monkeypatch.setattr(worker, "_run_locked_iteration", run_iteration)
    monkeypatch.setattr(worker, "_sleep_with_stop_check", sleep)

    with try_pipeline_lock(PipelineLock.CONTINUOUS):
        worker.run()
    assert worker.started_at_utc is None

    with exclusive_pipeline_work() as manual_work:
        worker.run()
    assert iterations == [1]
    assert len(sleeps) == 2
    assert not worker.running

    with try_pipeline_lock(PipelineLock.CONTINUOUS) as singleton:
        assert singleton is not None


def test_the_lock_is_free_before_its_connection_is_closed(monkeypatch):
    """PostgreSQL notices a closed connection late; the next job found the lock still taken."""
    free = []

    def invalidate(connection):
        with engine.connect() as other:
            free.append(other.scalar(text("SELECT pg_try_advisory_xact_lock(:space, :key)"),
                                     {"space": pipeline_lock._NAMESPACE, "key": int(PipelineLock.WORK)}))
        close(connection)

    close = Connection.invalidate
    monkeypatch.setattr(Connection, "invalidate", invalidate)
    with try_pipeline_lock(PipelineLock.WORK) as work:
        assert work is not None
    assert free == [True]
