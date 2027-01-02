"""Database-scoped coordination for the application pipelines."""
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from enum import IntEnum

from sqlalchemy import func, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.models.database import engine

_NAMESPACE = 0x544D5550


class PipelineLock(IntEnum):
    CONTINUOUS = 1
    WORK = 2


class PipelineLockLostError(RuntimeError):
    """The database session holding a pipeline lock is no longer available."""


@contextmanager
def try_pipeline_lock(key: PipelineLock) -> Iterator[Connection | None]:
    """Hold a PostgreSQL session lock without leaving a database transaction open."""
    with engine.connect() as connection:
        acquired = False
        try:
            connection.execution_options(isolation_level="AUTOCOMMIT")
            acquired = connection.scalar(select(func.pg_try_advisory_lock(_NAMESPACE, int(key))))
            yield connection if acquired else None
        finally:
            # PostgreSQL notices a closed connection only a moment later, and the next
            # job would still find the lock taken
            if acquired and not connection.invalidated:
                with suppress(SQLAlchemyError):
                    connection.scalar(select(func.pg_advisory_unlock(_NAMESPACE, int(key))))
            # Returning the physical connection to the pool could keep the lock
            # alive, especially if interrupted while PostgreSQL acquires it.
            connection.invalidate()


def is_pipeline_locked(key: PipelineLock) -> bool:
    """Whether any process holds the lock. Only looks, so it never blocks a starting job."""
    with engine.connect() as connection:
        return bool(connection.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
                "AND classid = :namespace AND objid = :key AND objsubid = 2 "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()))"
            ),
            {"namespace": _NAMESPACE, "key": int(key)},
        ))


def verify_pipeline_lock(connection: Connection) -> None:
    """Fail closed if the connection holding the session lock was lost."""
    if connection.closed or connection.invalidated:
        raise PipelineLockLostError("Pipeline lock connection was lost")
    try:
        connection.scalar(select(1))
    except SQLAlchemyError as exc:
        raise PipelineLockLostError("Pipeline lock connection was lost") from exc


@contextmanager
def exclusive_pipeline_work() -> Iterator[Connection]:
    """Run a manual job only when the database has no active pipeline work."""
    with try_pipeline_lock(PipelineLock.WORK) as connection:
        if connection is None:
            raise SystemExit("Another pipeline job is processing this database. Try again when it finishes.")
        yield connection
