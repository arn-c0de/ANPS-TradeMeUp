"""Calendar tab: reminders shortly before an event, shown in every tab by assets/calendar_reminders.js.

Which companies the user holds goes to the browser only, never to a log or ``cached_query``.
"""
import json
from collections.abc import Iterable
from datetime import datetime, timedelta

from src.gui.tabs.calendar.data import earnings_events
from src.gui.tabs.portfolio.news import HeldSecurity
from src.gui.utils.time_format import local_time
from src.services.event_calendar import economic_events

REFRESH_MS = 10 * 60 * 1000
LEAD_OPTIONS = [{"label": "No reminders", "value": "0"}, *(
    {"label": f"Remind {minutes} min before", "value": str(minutes)} for minutes in (10, 30, 60))]
DEFAULT_LEAD = "30"
_AHEAD = timedelta(hours=26)  # a page that stays open for a while without the server still knows the next ones


def coming_reminders(now: datetime, holdings: Iterable[HeldSecurity]) -> list[dict]:
    """Rate decisions, economic data and reports of the own companies in the next day, if their time is known."""
    first, last = local_time(now).date(), local_time(now + _AHEAD).date()
    reports, _ = earnings_events({holding.ticker: holding.name for holding in holdings if holding.has_reports},
                                 first, last, now)
    events = [event for event in (*economic_events(first, last), *reports) if event.at and now < event.at <= now + _AHEAD]
    return [{"at": int(event.at.timestamp() * 1000), "title": event.title, "detail": event.detail}
            for event in sorted(events, key=lambda event: (event.at, event.title))]


def reminders_json(now: datetime, holdings: Iterable[HeldSecurity]) -> str:
    return json.dumps(coming_reminders(now, holdings), ensure_ascii=False)
