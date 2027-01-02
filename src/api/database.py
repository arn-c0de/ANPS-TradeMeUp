"""Database sessions for the REST API's read-only routes."""
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Connection, event, text
from sqlalchemy.orm import Session

from src.models.database import SessionLocal, engine

_read_only_engine = engine.execution_options(postgresql_readonly=True)
_STATEMENT_TIMEOUT_MS = 15_000


@event.listens_for(_read_only_engine, "begin")
def _limit_statement_time(connection: Connection) -> None:
    # Apply the limit only to this transaction, preserving any shorter server limit.
    connection.execute(text("""
        SELECT set_config(
            'statement_timeout',
            LEAST(COALESCE(NULLIF(setting::integer, 0), :timeout_ms), :timeout_ms)::text,
            true
        )
        FROM pg_settings
        WHERE name = 'statement_timeout'
    """), {"timeout_ms": _STATEMENT_TIMEOUT_MS})


def get_api_db() -> Iterator[Session]:
    with SessionLocal(bind=_read_only_engine) as db:
        yield db


ApiSession = Annotated[Session, Depends(get_api_db)]
