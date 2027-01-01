from concurrent.futures import ThreadPoolExecutor
from queue import Full
from threading import Event
from time import monotonic, sleep

import pytest

from src.gui.utils.task_queue import TaskQueueManager, TaskStatus


def _wait_for_status(manager, task_id, status):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        if manager.get_task_status(task_id) == status:
            return
        sleep(0.01)
    assert manager.get_task_status(task_id) == status


def test_full_queue_rejects_submission_and_accepted_tasks_keep_priority():
    manager = TaskQueueManager(max_concurrent_tasks=1, max_queue_size=3)
    release = Event()
    ran = []
    try:
        running = manager.add_task("blocking", release.wait)
        _wait_for_status(manager, running, TaskStatus.RUNNING)
        first = manager.add_task("refresh", ran.append, "low")
        cancelled = manager.add_task("refresh", ran.append, "cancelled", priority=3)
        last = manager.add_task("refresh", ran.append, "high", priority=2)
        assert manager.get_task_status(first) == TaskStatus.PENDING
        with pytest.raises(Full):
            manager.add_task("refresh", ran.append, "rejected")
        assert manager.cancel_task(cancelled)
        assert manager.get_task_status(cancelled) == TaskStatus.CANCELLED
        release.set()
        _wait_for_status(manager, last, TaskStatus.COMPLETED)
        _wait_for_status(manager, first, TaskStatus.COMPLETED)
        assert ran == ["high", "low"]
        assert manager.get_queue_stats()["total_tasks"] == 4
    finally:
        release.set()
        manager.stop()


def test_stop_cancels_tasks_waiting_for_a_global_execution_slot():
    manager = TaskQueueManager(max_concurrent_tasks=1)
    release = Event()
    ran = Event()
    try:
        running = manager.add_task("blocking", release.wait)
        _wait_for_status(manager, running, TaskStatus.RUNNING)
        pending = manager.add_task("refresh", ran.set)
        with ThreadPoolExecutor(max_workers=1) as executor:
            stop = executor.submit(manager.stop)
            try:
                _wait_for_status(manager, pending, TaskStatus.CANCELLED)
            finally:
                release.set()
            stop.result(timeout=3)
        assert not ran.is_set()
        with pytest.raises(RuntimeError, match="stopped"):
            manager.add_task("refresh", ran.set)
        manager.start()
        restarted = manager.add_task("refresh", lambda: "done")
        _wait_for_status(manager, restarted, TaskStatus.COMPLETED)
        assert manager.get_task_result(restarted) == "done"
    finally:
        release.set()
        manager.stop()
