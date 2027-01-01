"""
Task Queue Manager for GUI Actions
Handles asynchronous task execution with queuing to prevent server overload
"""

import heapq
import itertools
import logging
import threading
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from queue import Full
from time import monotonic
from typing import Any

logger = logging.getLogger(__name__)


class TaskStatus(Enum):
    """Task execution status"""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class Task:
    """Represents a queued task"""
    task_id: str
    task_type: str  # e.g., "refresh_prediction", "load_news", etc.
    function: Callable
    args: tuple = field(default_factory=tuple)
    kwargs: dict = field(default_factory=dict)
    status: TaskStatus = TaskStatus.PENDING
    created_at: datetime = field(default_factory=datetime.now)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    result: Any = None
    error: Exception | None = None
    priority: int = 0  # Higher = more important
    sequence: int = 0  # Tie-breaker so equal priorities stay FIFO

    def __lt__(self, other):
        """Ordering for the priority queue: highest priority first, then FIFO."""
        if self.priority != other.priority:
            return self.priority > other.priority
        return self.sequence < other.sequence


class TaskQueueManager:
    """Run one priority queue per task type, with a shared execution limit."""

    def __init__(self, max_concurrent_tasks: int = 3, max_queue_size: int = 50):
        if max_concurrent_tasks < 1 or max_queue_size < 1:
            raise ValueError("Task queue limits must be positive")
        self.max_concurrent_tasks = max_concurrent_tasks
        self.max_queue_size = max_queue_size
        self._changed = threading.Condition()
        self._sequence = itertools.count()
        self._running = True
        self.queues: dict[str, list[Task]] = {}
        self.running_tasks: dict[str, Task] = {}
        self.completed_tasks: deque[Task] = deque(maxlen=100)
        self.workers: dict[str, threading.Thread] = {}
        self.stats = {
            "total_tasks": 0,
            "completed": 0,
            "failed": 0,
            "cancelled": 0,
            "avg_execution_time": 0.0,
        }

    def start(self):
        """Allow new tasks after a stop."""
        with self._changed:
            self._running = True
            self._changed.notify_all()

    def stop(self):
        """Cancel pending tasks and wait briefly for active workers."""
        with self._changed:
            self._running = False
            for pending in self.queues.values():
                for task in pending:
                    self._finish(task, TaskStatus.CANCELLED)
                pending.clear()
            workers = list(self.workers.values())
            self._changed.notify_all()

        deadline = monotonic() + 5.0
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(timeout=max(0, deadline - monotonic()))

    def add_task(self, task_type: str, function: Callable, *args, priority: int = 0, **kwargs) -> str:
        """Return the ID of an accepted task. Raise Full if its queue is full."""
        with self._changed:
            if not self._running:
                raise RuntimeError("The task queue is stopped")
            pending = self.queues.setdefault(task_type, [])
            if len(pending) >= self.max_queue_size:
                raise Full(f"Task queue is full for {task_type}")

            task = Task(str(uuid.uuid4()), task_type, function, args, kwargs,
                        priority=priority, sequence=next(self._sequence))
            if task_type not in self.workers:
                worker = threading.Thread(target=self._worker, args=(task_type,), daemon=True,
                                          name=f"TaskWorker-{task_type}")
                worker.start()
                self.workers[task_type] = worker
            heapq.heappush(pending, task)
            self.stats["total_tasks"] += 1
            self._changed.notify_all()
            return task.task_id

    def _worker(self, task_type: str):
        while True:
            with self._changed:
                pending = self.queues[task_type]
                self._changed.wait_for(lambda: not self._running or (
                    pending and len(self.running_tasks) < self.max_concurrent_tasks
                ))
                if not self._running:
                    del self.workers[task_type]
                    return
                task = heapq.heappop(pending)
                task.status = TaskStatus.RUNNING
                task.started_at = datetime.now()
                self.running_tasks[task.task_id] = task

            started = monotonic()
            status = TaskStatus.FAILED
            try:
                task.result = task.function(*task.args, **task.kwargs)
                status = TaskStatus.COMPLETED
            except BaseException as exc:
                logger.error("Task %s (%s) failed (%s)", task.task_id, task_type, type(exc).__name__)
            finally:
                with self._changed:
                    del self.running_tasks[task.task_id]
                    self._finish(task, status)
                    if status == TaskStatus.COMPLETED:
                        elapsed = monotonic() - started
                        self.stats["avg_execution_time"] = 0.2 * elapsed + 0.8 * self.stats["avg_execution_time"]
                    self._changed.notify_all()

    def _finish(self, task: Task, status: TaskStatus):
        task.status = status
        task.completed_at = datetime.now()
        self.stats[status.value] += 1
        self.completed_tasks.append(task)

    def get_task_status(self, task_id: str) -> TaskStatus | None:
        with self._changed:
            if task_id in self.running_tasks:
                return TaskStatus.RUNNING
            for task in reversed(self.completed_tasks):
                if task.task_id == task_id:
                    return task.status
            if any(task.task_id == task_id for pending in self.queues.values() for task in pending):
                return TaskStatus.PENDING
            return None

    def get_task_result(self, task_id: str) -> Any:
        with self._changed:
            for task in reversed(self.completed_tasks):
                if task.task_id == task_id and task.status == TaskStatus.COMPLETED:
                    return task.result
            return None

    def get_queue_stats(self) -> dict[str, Any]:
        with self._changed:
            queue_sizes = {task_type: len(pending) for task_type, pending in self.queues.items()}
            return {
                **self.stats,
                "running_tasks": len(self.running_tasks),
                "queue_sizes": queue_sizes,
                "total_queued": sum(queue_sizes.values()),
            }

    def cancel_task(self, task_id: str) -> bool:
        """Cancel a task that has not started yet."""
        with self._changed:
            for pending in self.queues.values():
                for index, task in enumerate(pending):
                    if task.task_id == task_id:
                        pending.pop(index)
                        heapq.heapify(pending)
                        self._finish(task, TaskStatus.CANCELLED)
                        return True
            return False


# Global task queue manager instance
_task_queue_manager: TaskQueueManager | None = None
_task_queue_lock = threading.Lock()


def get_task_queue() -> TaskQueueManager:
    """Get or create global task queue manager"""
    global _task_queue_manager

    if _task_queue_manager is None:
        with _task_queue_lock:
            # Double-check locking pattern
            if _task_queue_manager is None:
                _task_queue_manager = TaskQueueManager(max_concurrent_tasks=3)
                _task_queue_manager.start()

    return _task_queue_manager


def add_gui_task(task_type: str, function: Callable, *args, priority: int = 0, **kwargs) -> str:
    """
    Convenience function to add a GUI task to the queue

    Args:
        task_type: Type of task
        function: Function to execute
        *args: Positional arguments
        priority: Task priority
        **kwargs: Keyword arguments

    Returns:
        task_id: Unique task identifier
    """
    queue_mgr = get_task_queue()
    return queue_mgr.add_task(task_type, function, *args, priority=priority, **kwargs)
