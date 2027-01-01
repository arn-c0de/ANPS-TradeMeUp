"""Turning date query parameters into a UTC time range."""

from datetime import UTC, date, datetime, time
from re import fullmatch
from typing import Annotated

from fastapi import HTTPException
from pydantic import BeforeValidator, TypeAdapter

_datetime_adapter = TypeAdapter(datetime)


def _parse_bound(value: object) -> object:
    if not isinstance(value, str):
        return value
    if fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return date.fromisoformat(value)
    return _datetime_adapter.validate_python(value)


DateBound = Annotated[date | datetime, BeforeValidator(_parse_bound)]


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


def range_bounds(
    start_date: date | datetime | None, end_date: date | datetime | None,
) -> tuple[datetime | None, datetime | None]:
    start = range_start(start_date) if start_date is not None else None
    end = range_end(end_date) if end_date is not None else None
    if start is not None and end is not None and start > end:
        raise HTTPException(status_code=422, detail="start_date must be on or before end_date")
    return start, end
