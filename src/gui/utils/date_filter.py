"""Date filters of the tabs as conditions of a statement."""
from datetime import datetime

from src.gui.utils.time_format import day_end, day_start


def _normalize_date(value):
    if not value:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        return value.date()
    return value


def in_date_range(stmt, column, date_range):
    """Limit a statement to the days of a date filter, both included; either may be missing."""
    if not date_range or len(date_range) != 2:
        return stmt
    start, end = (_normalize_date(value) for value in date_range)
    if start:
        stmt = stmt.where(column >= day_start(start))
    if end:
        stmt = stmt.where(column <= day_end(end))
    return stmt
