"""Local times and human-readable time spans for the GUI.

The database returns UTC. Pass its values through ``local_time`` before formatting
them, otherwise they differ from the clock in the top bar.

The helpers for time spans exist because ``timedelta.seconds`` is not the span's length in
seconds - it is the sub-day remainder. Formatting straight off that attribute
renders a 25-hour-old record as "1h ago".
"""
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta

SECONDS_PER_HOUR = 3600
SECONDS_PER_MINUTE = 60


def local_time(value: datetime) -> datetime:
    """A stored time in the time zone of the system; without a zone it counts as UTC."""
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone()


def day_start(day: date) -> datetime:
    """First moment of a local day, e.g. for the start of a date filter."""
    return datetime.combine(day, time.min).astimezone()


def day_end(day: date) -> datetime:
    """Last moment of a local day, e.g. for the end of a date filter."""
    return datetime.combine(day, time.max).astimezone()


def sum_by_local_time(rows: Iterable[tuple], *, hourly: bool = False) -> list[tuple]:
    """Add up (hour, number, ...) rows per local day, or per local hour, in order of time.

    PostgreSQL groups by the day of its own time zone, which is UTC here. So let it
    group by hour and add the hours up with this function.
    """
    totals: dict[date, list] = {}
    for hour, *numbers in rows:
        local = local_time(hour).replace(tzinfo=None)
        key = local if hourly else local.date()
        totals[key] = [old + new for old, new in zip(totals.get(key, [0] * len(numbers)), numbers, strict=True)]
    return [(key, *totals[key]) for key in sorted(totals)]


def format_duration(delta: timedelta, *, suffix: str = "") -> str:
    """Render a positive duration as ``3d`` / ``5h`` / ``12m`` / ``just now``.

    Args:
        delta: The span to render. Negative spans render as ``just now``.
        suffix: Appended to the number, e.g. ``" ago"`` or ``" left"``.
    """
    total_seconds = delta.total_seconds()
    if total_seconds < SECONDS_PER_MINUTE:
        return "just now" if not suffix.strip() or suffix.strip() == "ago" else f"0m{suffix}"

    if total_seconds >= 86400:
        return f"{int(total_seconds // 86400)}d{suffix}"
    if total_seconds >= SECONDS_PER_HOUR:
        return f"{int(total_seconds // SECONDS_PER_HOUR)}h{suffix}"
    return f"{int(total_seconds // SECONDS_PER_MINUTE)}m{suffix}"


def format_time_ago(delta: timedelta) -> str:
    """Render how long ago something happened, e.g. ``3d ago``."""
    return format_duration(delta, suffix=" ago")


def format_time_left(delta: timedelta) -> str:
    """Render how much time remains, e.g. ``5h left``; ``expired`` once past."""
    if delta.total_seconds() <= 0:
        return "expired"
    return format_duration(delta, suffix=" left")
