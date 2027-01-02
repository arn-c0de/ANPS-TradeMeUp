"""Date filters of the tabs as conditions of a statement."""
from datetime import date, datetime, timedelta

from dash import Input, Output, State, dcc

from src.gui.utils.ticks import tab_tick
from src.gui.utils.time_format import day_end, day_start

# The day a filter was last known to end on; at first the day the page was loaded
_FOLLOW_TODAY = """
function(tick, end, id, named) {
    const day = time => {
        const date = new Date(time);
        return [date.getFullYear(), date.getMonth() + 1, date.getDate()].map(n => String(n).padStart(2, '0')).join('-');
    };
    const days = window.tradeMeUpFilterDays || (window.tradeMeUpFilterDays = {});
    const before = days[id] || day(window.performance.timeOrigin);
    const today = days[id] = day(Date.now());
    return !named && today > before && end && end.slice(0, 10) === before ? today : window.dash_clientside.no_update;
}
"""


def date_range_picker(picker_id: str, *, days: int | None = None, start: date | None = None,
                      end: date | None = None, presets: bool = False, **props) -> dcc.DatePickerRange:
    """Date filter of a tab; all of them look and work the same.

    Args:
        days: Start with the last days up to today instead of ``start`` and ``end``.
        presets: Offer quick choices such as "7 days" in the calendar (assets/date_fields.js).
            Leave them out where a neighbouring control does the same. Register keep_preset(), too.
    """
    today = date.today()
    if days is not None:
        start, end = today - timedelta(days=days), today
    options = {
        "display_format": "YYYY-MM-DD",
        "first_day_of_week": 1,
        "minimum_nights": 0,  # a single day is a range, too
        "max_date_allowed": today,
        "clearable": True,
        "start_date_placeholder_text": "From",
        "end_date_placeholder_text": "To",
        "className": "date-presets" if presets else None,
    }
    if not start:
        # Two months are shown: the last one and this one, not the next one
        options["initial_visible_month"] = (today.replace(day=1) - timedelta(days=1)).replace(day=1).isoformat()
    options = {name: value for name, value in (options | props).items() if value is not None}
    return dcc.DatePickerRange(id=picker_id, start_date=start, end_date=end, **options)


def follow_today(app, filter_id: str, tab: str, *, unless: str | None = None) -> None:
    """Move the end of a date filter along when a page stays open over midnight.

    The end is a fixed date, so everything new would be missing from the next day on.
    An end before today was picked on purpose and stays. While the store ``unless`` holds
    the name of a range, the tab moves both dates itself.
    """
    app.clientside_callback(
        _FOLLOW_TODAY,
        Output(filter_id, "end_date"),
        tab_tick(tab),
        State(filter_id, "end_date"),
        State(filter_id, "id"),
        *([State(unless, "data")] if unless else []),
        prevent_initial_call=True,
    )


def keep_preset(app, filter_id: str) -> None:
    """Remember the quick choice of a date filter, as "the last 30 days" and not as two dates."""
    app.clientside_callback(
        """
        function(start, end, id) {
            const none = window.dash_clientside.no_update;
            return (window.tradeMeUpKeepPreset && window.tradeMeUpKeepPreset(id, start, end)) || [none, none];
        }
        """,
        Output(filter_id, "start_date", allow_duplicate=True),
        Output(filter_id, "end_date", allow_duplicate=True),
        Input(filter_id, "start_date"),
        Input(filter_id, "end_date"),
        State(filter_id, "id"),
        prevent_initial_call="initial_duplicate",
    )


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
