"""Shared retention helpers for the system_logs table."""

from datetime import UTC, datetime, timedelta

MAX_SYSTEM_LOG_ROWS = 20_000
LOG_RETENTION_HOURS = 24


def prune_system_logs() -> None:
    """Delete expired logs and keep the table below the max row target."""
    try:
        from sqlalchemy import delete, func, select, text

        from src.models.database import SessionLocal
        from src.models.system_logs import SystemLog
        from src.utils.pipeline_control import PAUSE_COMPONENT, not_pause_marker

        cutoff = datetime.now(UTC) - timedelta(hours=LOG_RETENTION_HOURS)

        with SessionLocal() as db:
            db.execute(
                delete(SystemLog)
                .where(SystemLog.timestamp < cutoff, not_pause_marker())
                .execution_options(synchronize_session=False)
            )

            total = db.scalar(select(func.count(SystemLog.log_id))) or 0
            excess = total - MAX_SYSTEM_LOG_ROWS
            if excess > 0:
                db.execute(
                    text(
                        "DELETE FROM system_logs WHERE log_id IN "
                        "(SELECT log_id FROM system_logs WHERE component IS DISTINCT FROM :pause "
                        "ORDER BY log_id ASC LIMIT :n)"
                    ),
                    {"n": excess, "pause": PAUSE_COMPONENT},
                )

            db.commit()
    except Exception:
        pass
