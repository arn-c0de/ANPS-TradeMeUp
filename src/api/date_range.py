"""Turning date query parameters into a UTC time range."""

from datetime import UTC, date, datetime, time


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def range_start(value: date | datetime) -> datetime:
    """First moment of a plain date; a datetime is used as given."""
    if isinstance(value, datetime):
        return _utc(value)
    return datetime.combine(value, time.min, tzinfo=UTC)


def range_end(value: date | datetime) -> datetime:
    """Last moment of a plain date, so that the end day belongs to the range."""
    if isinstance(value, datetime):
        return _utc(value)
    return datetime.combine(value, time.max, tzinfo=UTC)
