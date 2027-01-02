"""Pause switch of the continuous pipeline, shared through the database.

The worker often runs in another container than the GUI. A paused pipeline has
one row in ``system_logs``, so the pause also survives a restart. Clearing or
pruning the logs must keep that row: see :func:`not_pause_marker`.
"""
from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.orm import Session

from src.models.database import get_scoped_session
from src.models.system_logs import SystemLog

PAUSE_COMPONENT = "pipeline_pause"


def not_pause_marker() -> ColumnElement[bool]:
    """Condition that protects the pause from bulk deletes of log rows."""
    return SystemLog.component.is_distinct_from(PAUSE_COMPONENT)


def is_pipeline_paused() -> bool:
    with get_scoped_session() as db:
        return db.scalar(
            select(SystemLog.log_id).where(SystemLog.component == PAUSE_COMPONENT).limit(1)
        ) is not None


def clear_pause(db: Session) -> None:
    """Remove the pause as part of the caller's transaction."""
    db.execute(delete(SystemLog).where(SystemLog.component == PAUSE_COMPONENT))


def set_pipeline_paused(paused: bool) -> None:
    with get_scoped_session() as db:
        clear_pause(db)
        if paused:
            db.add(SystemLog(
                message="Continuous pipeline paused",
                level="WARNING",
                source="control",
                component=PAUSE_COMPONENT,
            ))
