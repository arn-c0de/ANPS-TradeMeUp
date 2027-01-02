"""Shared retention helpers for the system_logs table."""

from datetime import UTC, datetime, timedelta

MAX_SYSTEM_LOG_ROWS = 20_000
LOG_RETENTION_HOURS = 24


def prune_system_logs() -> None:
    """Delete expired logs and keep the table below the max row target."""
    try:
        from sqlalchemy import delete, func, select

        from src.models.database import SessionLocal
        from src.models.system_logs import SystemLog
        from src.utils.pipeline_control import not_control_row

        cutoff = datetime.now(UTC) - timedelta(hours=LOG_RETENTION_HOURS)

        with SessionLocal() as db:
            db.execute(
                delete(SystemLog)
                .where(SystemLog.timestamp < cutoff, not_control_row())
                .execution_options(synchronize_session=False)
            )

            total = db.scalar(select(func.count(SystemLog.log_id))) or 0
            excess = total - MAX_SYSTEM_LOG_ROWS
            if excess > 0:
                oldest = select(SystemLog.log_id).where(not_control_row()).order_by(SystemLog.log_id).limit(excess)
                db.execute(
                    delete(SystemLog).where(SystemLog.log_id.in_(oldest)).execution_options(synchronize_session=False)
                )

            db.commit()
    except Exception:
        pass
