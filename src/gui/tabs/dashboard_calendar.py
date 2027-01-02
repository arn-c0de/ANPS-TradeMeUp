"""Dashboard card with what comes next: predictions that end, rate decisions and economic data, holidays."""
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from dash import Output, html

from src.gui.tabs.dashboard_overview import kv_row, note
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.ticks import calm_tick, live_callback
from src.gui.utils.time_format import local_time
from src.models.database import engine, utc_now
from src.services.event_calendar import CalendarEvent, economic_events, ending_predictions
from src.services.market_hours import EXCHANGES, upcoming_events

_DAYS_SHOWN = 5
_EVENTS_SHOWN = 4
_ECONOMY_SHOWN = 4
_ECONOMY_DAYS = 45

# Most predicted securities trade there; elsewhere a holiday can shift the end by a day
_NEW_YORK = next(exchange for exchange in EXCHANGES if exchange.code == "NYC")


def _ending_predictions(db_engine) -> list[list]:
    """[ISO day, number] of the predictions without a final result, by the day they end."""
    days = Counter()
    for day, _, _, count in ending_predictions(db_engine):
        days[day] += count
    return [[day, days[day]] for day in sorted(days)]


def _day(day: date, today: date) -> str:
    return {0: "Today", 1: "Tomorrow"}.get((day - today).days, f"{day:%a, %d %b}")


def coming_economy(now: datetime) -> list[CalendarEvent]:
    """The next rate decisions and economic data."""
    today = local_time(now).date()
    events = [event for event in economic_events(today, today + timedelta(days=_ECONOMY_DAYS))
              if event.at is None or event.at > now]
    return sorted(events, key=lambda event: (event.day, event.at.timestamp() if event.at else 0))[:_ECONOMY_SHOWN]


def calendar_card(ending: list[list], events: list[dict], now: datetime, economy: Sequence[CalendarEvent] = ()) -> html.Div:
    session_day = now.astimezone(ZoneInfo(_NEW_YORK.timezone)).date()
    today = local_time(now).date()  # the words follow the clock of the user
    days = [(date.fromisoformat(day), count) for day, count in ending]
    waiting = sum(count for day, count in days if day < session_day)
    coming = [(day, count) for day, count in days if day >= session_day]
    later = sum(count for _, count in coming[_DAYS_SHOWN:])
    return html.Div([
        html.Div("Predictions that end", className="overview-heading mt-0",
                 title="After the close in New York. At other exchanges it can be a day earlier or later."),
        *(kv_row(_day(day, today), html.Strong(f"{count:,}")) for day, count in coming[:_DAYS_SHOWN]),
        kv_row("Later", html.Strong(f"{later:,}")) if later else None,
        kv_row(html.Span("Ended, no result yet", title="The pipeline evaluates them on its next runs"),
               html.Strong(f"{waiting:,}", className="text-warning")) if waiting else None,
        None if days else note("No open predictions."),
        html.Div("Central banks and economic data", className="overview-heading") if economy else None,
        *(html.Div([
            html.Span(_day(event.day, today), className="calendar-day"),
            html.Div([html.Div(event.title),
                      html.Small(f"{local_time(event.at):%H:%M}" if event.at else "No fixed time", className="text-muted")]),
        ], className="calendar-event", title=event.detail) for event in economy),
        html.Div("Exchanges", className="overview-heading"),
        *(html.Div([
            html.Span(_day(date.fromisoformat(event["date"]), today), className="calendar-day"),
            html.Div([html.Div(event["text"]), html.Small(event["cities"], className="text-muted")]),
        ], className="calendar-event") for event in events),
        None if events else note("No holidays in the next weeks."),
    ])


def register_callbacks(app) -> None:
    @live_callback(app, Output("overview-calendar", "children"), calm_tick(), card="calendar-card")
    @safe_callback(default_return=note("Could not be loaded. Details are in the server log."))
    def update_calendar(_tick):
        now = utc_now()
        return calendar_card(_ending_predictions(engine), upcoming_events(now, _EVENTS_SHOWN), now, coming_economy(now))
