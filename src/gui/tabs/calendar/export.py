"""Calendar tab: events as an iCalendar file (RFC 5545) for other calendars."""
import hashlib
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from src.gui.tabs.calendar.kinds import KINDS
from src.services.event_calendar import CalendarEvent

EXPORTED = KINDS.keys() - {"news", "prediction", "signal", "day_trading"}  # those change every hour, or are the same every day
EXPORTED_DAYS = 365
_LINE_BYTES = 75


def _escaped(text: str) -> str:
    text = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return "\\n".join(text.splitlines())


def _folded(line: str) -> str:
    """Long lines continue on the next one after a space; characters stay whole."""
    parts, part, size = [], "", 0
    for char in line:
        width = len(char.encode())
        if size + width > _LINE_BYTES:
            parts.append(part)
            part, size = " ", 1
        part += char
        size += width
    return "\r\n".join([*parts, part])


def _entry(event: CalendarEvent, stamp: str) -> list[str]:
    # The same event keeps its id, so that a second import replaces it
    symbol = event.companies[0][0] if event.kind == "earnings" else event.title
    name = hashlib.sha256(f"{event.kind}|{event.day}|{symbol}".encode()).hexdigest()[:24]
    if event.at:
        times = [f"DTSTART:{event.at.astimezone(UTC):%Y%m%dT%H%M%SZ}"]
    else:
        times = [f"DTSTART;VALUE=DATE:{event.day:%Y%m%d}", f"DTEND;VALUE=DATE:{event.day + timedelta(days=1):%Y%m%d}"]
    return ["BEGIN:VEVENT", f"UID:{name}@trademeup", f"DTSTAMP:{stamp}", *times, f"SUMMARY:{_escaped(event.title)}",
            *([f"DESCRIPTION:{_escaped(event.detail)}"] if event.detail else []),
            *([f"URL:{event.link}"] if event.link else []),
            f"CATEGORIES:{_escaped(KINDS[event.kind][1])}", "TRANSP:TRANSPARENT", "END:VEVENT"]


def to_ics(events: Iterable[CalendarEvent], now: datetime) -> str:
    stamp = f"{now.astimezone(UTC):%Y%m%dT%H%M%SZ}"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//TradeMeUp//Calendar//EN",
             *(line for event in events if not event.routine for line in _entry(event, stamp)), "END:VCALENDAR"]
    return "\r\n".join(map(_folded, lines)) + "\r\n"
