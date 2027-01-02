"""
Statistics Tab - Utility Functions
Date handling and range resolution utilities
"""

from datetime import UTC, date, datetime, timedelta

from src.gui.utils.time_format import day_end, day_start

# The cause goes to the log: it can contain SQL and connection details
LOAD_FAILED_TEXT = "Could not be loaded. Details are in the server log."
LOAD_FAILED = LOAD_FAILED_TEXT.replace(". ", "<br>")


def _coerce_datetime(value, is_end=False):
    """Coerce various date/time types to timezone-aware datetimes.

    The columns they are compared with are timezone-aware. A naive bound is
    read in the time zone of the database session, which shifted the window
    by the offset to UTC. A picked day is a day of the local time.
    """
    if not value:
        return None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        value = parsed if "T" in value or ":" in value else parsed.date()
    if isinstance(value, datetime):
        return value if value.tzinfo else value.astimezone()
    if isinstance(value, date):
        return day_end(value) if is_end else day_start(value)
    return None


def _parse_date_range(date_range):
    """Parse date range tuple into start and end datetimes."""
    if not date_range or len(date_range) != 2:
        return None, None
    return _coerce_datetime(date_range[0], is_end=False), _coerce_datetime(date_range[1], is_end=True)


_QUICK_FILTER_DAYS = {"7d": 7, "30d": 30, "90d": 90, "1y": 365}


def _filter_after_date_change(start_date, end_date, active_filter):
    """Quick filter that still applies to the picked dates, or None.

    The quick buttons set the date picker themselves. Any other dates were
    chosen by hand and must not be overruled by the last button.
    """
    if not active_filter:
        return None
    now = datetime.now()
    if active_filter == "all":
        expected = (None, None)
    else:
        if active_filter in _QUICK_FILTER_DAYS:
            span = timedelta(days=_QUICK_FILTER_DAYS[active_filter])
        else:
            span = timedelta(hours=int(active_filter.removeprefix("custom-").rstrip("h")))
        expected = ((now - span).date().isoformat(), now.date().isoformat())
    picked = tuple(str(value)[:10] if value else None for value in (start_date, end_date))
    return active_filter if picked == expected else None


def _resolve_stats_date_range(start_date, end_date, active_filter):
    """Resolve (start, end) from quick-select active_filter or explicit start/end dates."""
    if active_filter and active_filter != "all":
        if active_filter.endswith("h"):
            hours = None
            if active_filter.startswith("custom-"):
                try:
                    hours = int(active_filter.split("-", 1)[1].rstrip("h"))
                except ValueError:
                    hours = None
            else:
                try:
                    hours = int(active_filter.rstrip("h"))
                except ValueError:
                    hours = None
            if hours:
                end = datetime.now(UTC)
                start = end - timedelta(hours=hours)
                return (start, end)
    if start_date or end_date:
        return (start_date, end_date)
    return None
