"""Database-scoped coordination for the application pipelines."""
from collections.abc import Iterator
from contextlib import contextmanager
from enum import IntEnum

from sqlalchemy import func, select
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
        try:
            connection.execution_options(isolation_level="AUTOCOMMIT")
            acquired = connection.scalar(select(func.pg_try_advisory_lock(_NAMESPACE, int(key))))
            yield connection if acquired else None
        finally:
            # Returning the physical connection to the pool could keep the lock
            # alive, especially if interrupted while PostgreSQL acquires it.
            connection.invalidate()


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
