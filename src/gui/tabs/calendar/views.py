"""Calendar tab: the month, the selected day and the list."""
from collections import Counter
from collections.abc import Iterator
from datetime import date, timedelta
from itertools import count, groupby

import dash_bootstrap_components as dbc
from dash import html

from src.gui.tabs.calendar.kinds import KINDS
from src.gui.tabs.dashboard_overview import chart_link, note
from src.gui.utils.article_companies import company_logos
from src.gui.utils.article_list import mood_icon
from src.gui.utils.icons import icon
from src.gui.utils.time_format import local_time
from src.services.event_calendar import CalendarEvent, economic_coverage
from src.utils.urls import public_web_link

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_EVENTS_PER_CELL = 3


def month_range(day: date) -> tuple[date, date]:
    """First and last day of the month."""
    first = day.replace(day=1)
    return first, (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)


def grid_range(day: date) -> tuple[date, date]:
    """The full weeks, Monday to Sunday, that hold the month."""
    first, last = month_range(day)
    return first - timedelta(days=first.weekday()), last + timedelta(days=6 - last.weekday())


def _kind_icon(kind: str, **props) -> html.I:
    return icon(KINDS[kind][0], f"cal-{kind}", **props)


def _held_icon(event: CalendarEvent) -> html.I | None:
    return icon("briefcase", "cal-held", title="You hold this") if event.held else None


def _by_day(events: list[CalendarEvent]) -> dict[date, list[CalendarEvent]]:
    return {day: list(items) for day, items in groupby(events, key=lambda event: event.day)}


def _cell(day: date, events: list[CalendarEvent], month: int, selected: date, today: date) -> html.Button:
    classes = ["cal-cell", "other-month" if day.month != month else "", "weekend" if day.weekday() > 4 else "",
               "today" if day == today else "", "selected" if day == selected else ""]
    # One line less if the number of the remaining ones needs it
    shown = events if len(events) <= _EVENTS_PER_CELL else events[:_EVENTS_PER_CELL - 1]
    kinds = Counter(event.kind for event in events)
    return html.Button(
        [
            html.Span(day.day, className="cal-number"),
            html.Span([
                *(html.Span([_kind_icon(event.kind), _held_icon(event), html.Span(event.title)], className="cal-line", title=event.title)
                  for event in shown),
                html.Span(f"+{len(events) - len(shown)} more", className="cal-more") if len(shown) < len(events) else None,
            ], className="cal-lines"),
            html.Span([_kind_icon(kind) for kind in kinds], className="cal-icons"),  # on phones instead
        ],
        id={"type": "calendar-cell", "day": day.isoformat()}, n_clicks=0,
        className=" ".join(filter(None, classes)),
        **{"aria-label": f"{day:%A, %d %B}, {len(events)} event{'' if len(events) == 1 else 's'}",
           "aria-pressed": str(day == selected).lower()},
    )


def month_grid(events: list[CalendarEvent], selected: date, today: date) -> html.Div:
    start, end = grid_range(selected)
    by_day = _by_day(events)
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    return html.Div([
        *(html.Div(name, className="cal-weekday") for name in _WEEKDAYS),
        *(_cell(day, by_day.get(day, []), selected.month, selected, today) for day in days),
    ], className="cal-grid")


def event_row(event: CalendarEvent, numbers: Iterator[int]) -> html.Div:
    """``numbers`` keeps the chart buttons of one company apart."""
    url = public_web_link(event.link)
    title = html.A(event.title, href=url, target="_blank", rel="noopener noreferrer") if url else event.title
    if event.kind == "earnings":
        companies = chart_link(f"calendar-{next(numbers)}", *event.companies[0])
    else:
        companies = company_logos(list(event.companies)) if event.companies else None
    return html.Div([
        html.Span(_kind_icon(event.kind), title=KINDS[event.kind][1], className="cal-badge"),
        html.Span(f"{local_time(event.at):%H:%M}" if event.at else "All day", className="cal-time"),
        html.Div([
            html.Div(title, className="cal-title"),
            html.Div(event.detail, className=f"small {event.tone or 'text-muted'}") if event.detail else None,
            companies,
        ], className="cal-text"),
        _held_icon(event),
        mood_icon(event.sentiment),
    ], className="cal-event")


def distance(day: date, today: date) -> str:
    days = (day - today).days
    return {-1: "yesterday", 0: "today", 1: "tomorrow"}.get(
        days, f"in {days} days" if days > 0 else f"{-days} days ago")


def _day_name(day: date, today: date) -> list:
    return [f"{day:%A, %d %B} ", html.Small(distance(day, today), className="text-muted")]


def next_row(events: list[CalendarEvent], today: date) -> html.Div | None:
    """Buttons that select the day of the next event of each kind."""
    if not events:
        return None
    return html.Div([
        html.Button([
            html.Span(_kind_icon(event.kind), className="cal-badge"),
            html.Span([html.Span(event.title, className="cal-next-title"),
                       html.Small(f"{event.day:%a, %d %b}, {distance(event.day, today)}")]),
        ], id={"type": "calendar-jump", "kind": event.kind, "day": event.day.isoformat()}, n_clicks=0,
           className="cal-next", title=f"Next of {KINDS[event.kind][1].lower()}: {event.title}")
        for event in events
    ], className="cal-next-row")


def day_panel(events: list[CalendarEvent], selected: date, today: date) -> html.Div:
    numbers = count()
    shown = [event_row(event, numbers) for event in events if event.day == selected]
    return html.Div([
        html.H6(_day_name(selected, today)),
        *(shown or [note("No events on this day with these filters.")]),
    ], className="cal-panel")


def event_list(events: list[CalendarEvent], today: date) -> html.Div:
    numbers = count()
    if not events:
        return html.Div(note("No events in this month with these filters."))
    return html.Div([
        html.Section([
            html.H6(_day_name(day, today), className="text-info" if day == today else None),
            *(event_row(event, numbers) for event in items),
        ], className="cal-section") for day, items in _by_day(events).items()
    ])


def coverage_note(selected: date, kinds: list[str]) -> html.P | None:
    """Says so if the dates of central banks and economic data are not known for the whole month."""
    start, end = economic_coverage()
    first, last = month_range(selected)
    if not {"central_bank", "economy"} & set(kinds) or start <= first and last <= end:
        return None
    return note(f"Dates of central banks and economic data are only known from {start:%B %Y} to {end:%B %Y}.")


def calendar_view(view: str, events: list[CalendarEvent], selected: date, today: date, kinds: list[str],
                  coming: list[CalendarEvent]) -> html.Div:
    if view == "list":
        content = event_list(events, today)
    else:
        content = dbc.Row([
            dbc.Col(month_grid(events, selected, today), lg=8, xxl=9),
            dbc.Col(day_panel(events, selected, today), lg=4, xxl=3),
        ], className="row-gap-3")
    return html.Div([next_row(coming, today), content, coverage_note(selected, kinds)])
