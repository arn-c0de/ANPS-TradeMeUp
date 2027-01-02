"""Pause switch of the continuous pipeline, shared through the database.

The worker often runs in another container than the GUI. A paused pipeline has
one row in ``system_logs``, so the pause also survives a restart. Clearing or
pruning the logs must keep that row, and a stop request the worker has not read yet:
see :func:`not_control_row`.
"""
from datetime import timedelta

from sqlalchemy import ColumnElement, and_, delete, or_, select
from sqlalchemy.orm import Session

from src.models.database import get_scoped_session, utc_now
from src.models.system_logs import SystemLog

PAUSE_COMPONENT = "pipeline_pause"
PAUSE_SOURCE = "control"
STOP_COMPONENT, STOP_MESSAGE = "continuous_pipeline", "STOP_REQUEST"
# The worker looks for it between two steps, and a step can take long
STOP_KEPT = timedelta(hours=1)


def not_control_row() -> ColumnElement[bool]:
    """Condition that protects the pause and a recent stop request from bulk deletes of log rows."""
    return and_(
        SystemLog.component.is_distinct_from(PAUSE_COMPONENT),
        or_(SystemLog.component.is_distinct_from(STOP_COMPONENT), SystemLog.message != STOP_MESSAGE,
            SystemLog.timestamp < utc_now() - STOP_KEPT),
    )


def is_pipeline_paused() -> bool:
    with get_scoped_session() as db:
        return db.scalar(
            # The source lets the index on (source, timestamp) answer what is asked before every phase
            select(SystemLog.log_id).where(
                SystemLog.source == PAUSE_SOURCE, SystemLog.component == PAUSE_COMPONENT).limit(1)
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
                source=PAUSE_SOURCE,
                component=PAUSE_COMPONENT,
            ))
