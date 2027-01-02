"""Calendar tab: day, week, month, year and list."""
from collections import Counter
from collections.abc import Collection, Iterator
from datetime import date, datetime, timedelta
from itertools import count, groupby

import dash_bootstrap_components as dbc
from dash import html

from src.gui.tabs.calendar.kinds import KINDS
from src.gui.tabs.calendar.recommendations import BUY, SELL, WAIT, Outlook, Verdict
from src.gui.tabs.dashboard_overview import chart_link, note
from src.gui.utils.article_companies import company_logos
from src.gui.utils.article_list import mood_icon
from src.gui.utils.icons import direction_icon, icon
from src.gui.utils.key_figures import counted
from src.gui.utils.price_format import percent_change
from src.gui.utils.time_format import day_end, day_start, local_time
from src.services.event_calendar import CalendarEvent, economic_coverage
from src.services.event_hit_rate import CALM, DAYS, Score
from src.services.portfolio_advice import MIN_SCORED, waiting_time, yardstick
from src.strategies.catalog import load_strategies
from src.strategies.schedule import INTRADAY, dated
from src.utils.company_names import short_name
from src.utils.urls import public_web_link

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_EVENTS_PER_CELL = 3
_VERDICTS_PER_EVENT = 4
_STRONGEST = 5
_STRATEGIES_SHOWN = 3  # more of them are folded up
_DOTS_PER_DAY = 3

DAY, WEEK, MONTH, YEAR, LIST = "day", "week", "month", "year", "list"
VIEWS = {DAY: ("calendar", "Day"), WEEK: ("columns-2", "Week"), MONTH: ("calendar-days", "Month"),
         YEAR: ("grid-2x2", "Year"), LIST: ("list", "List")}
# The same on every session, or too many to find anything in a year
NOT_IN_YEAR = frozenset({"news", "day_trading"})


def month_range(day: date) -> tuple[date, date]:
    """First and last day of the month."""
    first = day.replace(day=1)
    return first, (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)


def grid_range(day: date) -> tuple[date, date]:
    """The full weeks, Monday to Sunday, that hold the month."""
    first, last = month_range(day)
    return first - timedelta(days=first.weekday()), last + timedelta(days=6 - last.weekday())


def shown_range(view: str, day: date) -> tuple[date, date]:
    """First and last day a view is about; the month also shows the days around it."""
    if view == DAY:
        return day, day
    if view == WEEK:
        monday = day - timedelta(days=day.weekday())
        return monday, monday + timedelta(days=6)
    if view == YEAR:
        return date(day.year, 1, 1), date(day.year, 12, 31)
    return month_range(day)


def step(view: str, day: date, forward: bool, today: date) -> date:
    """Day to select in the next or previous period: today if it is in there, or the first."""
    if view == DAY:
        return day + timedelta(days=1 if forward else -1)
    first, last = shown_range(view, day)
    first, last = shown_range(view, last + timedelta(days=1) if forward else first - timedelta(days=1))
    return today if first <= today <= last else first


def _open_button(content, view: str, day: date, place: str, class_name: str, title: str) -> html.Button:
    """Opens a view at a day; ``place`` keeps the ids of two buttons for the same apart."""
    return html.Button(content, id={"type": "calendar-open", "view": view, "day": day.isoformat(), "place": place},
                       n_clicks=0, className=class_name, title=title)


def period_title(view: str, day: date) -> list:
    """Name of the period; month and year open their own view."""
    first, last = shown_range(view, day)
    before = {DAY: f"{day:%A}, {day.day}", LIST: "",
              WEEK: f"Week {day.isocalendar().week}, {first.day}{'' if first.month == last.month else f' {first:%b}'} to {last.day}"}.get(view)
    # A week belongs to the month in which it ends, as in its name
    named = last if view == WEEK else day
    return [
        html.Span(before) if before else None,
        None if view == YEAR else _open_button(f"{named:%B}", MONTH, named, "title", "cal-crumb", "Show this month"),
        _open_button(str(named.year), YEAR, named, "title", "cal-crumb", "Show this year"),
    ]


def _kind_icon(kind: str, **props) -> html.I:
    return icon(KINDS[kind][0], f"cal-{kind}", **props)


def _held_icon(event: CalendarEvent) -> html.I | None:
    return icon("briefcase", "cal-held", title="You hold this") if event.held else None


def _by_day(events: list[CalendarEvent]) -> dict[date, list[CalendarEvent]]:
    return {day: list(items) for day, items in groupby(events, key=lambda event: event.day)}


def _summed_up(kind: str, text: str, title: str) -> html.Span:
    return html.Span([_kind_icon(kind), html.Span(text)], className="cal-line cal-routine", title=title)


def _entries(events: list[CalendarEvent], strategies: int = 1) -> list[tuple[CalendarEvent | None, html.Span]]:
    """Lines for a day; those that sum up several events have no event.

    More than ``strategies`` strategy days share a line, so that they do not hide the other events.
    What happens every day or week shares the last one.
    """
    special = [event for event in events if not event.routine]
    routine = [event for event in events if event.routine]
    planned = [event for event in special if event.kind == "strategy"]
    if len(planned) > strategies:
        special = [event for event in special if event.kind != "strategy"]
    else:
        planned = []
    if len(routine) == 1:
        special, routine = special + routine, []
    lines = [(event, html.Span([_kind_icon(event.kind), _held_icon(event), html.Span(event.title)],
                               className="cal-line", title=event.title)) for event in special]
    if planned:
        lines.append((None, _summed_up("strategy", f"{len(planned)} strategies", "\n".join(event.title for event in planned))))
    if routine:
        text = f"{len(routine)} daily times"
        lines.append((None, _summed_up("day_trading", text, f"{text}: trading hours and strategies")))
    return lines


def _cell(day: date, events: list[CalendarEvent], month: int, selected: date, today: date) -> html.Button:
    classes = ["cal-cell", "other-month" if day.month != month else "", "weekend" if day.weekday() > 4 else "",
               "today" if day == today else "", "selected" if day == selected else ""]
    entries = _entries(events)
    # One line less if the number of the remaining ones needs it
    shown = entries if len(entries) <= _EVENTS_PER_CELL else entries[:_EVENTS_PER_CELL - 1]
    kinds = Counter(event.kind for event in events)
    return html.Button(
        [
            html.Span(day.day, className="cal-number"),
            html.Span([
                *(line for _, line in shown),
                html.Span(f"+{len(entries) - len(shown)} more", className="cal-more") if len(shown) < len(entries) else None,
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
    rows = [html.Div(className="cal-weekday"), *(html.Div(name, className="cal-weekday") for name in _WEEKDAYS)]
    for offset in range(0, (end - start).days + 1, 7):
        week = [start + timedelta(days=offset + place) for place in range(7)]
        opened = next((day for day in (selected, today) if day in week), week[0])
        number = week[0].isocalendar().week
        rows.append(_open_button(str(number), WEEK, opened, "number", "cal-week-number", f"Show week {number}"))
        rows.extend(_cell(day, by_day.get(day, []), selected.month, selected, today) for day in week)
    return html.Div(rows, className="cal-grid")


def _expected(verdict: Verdict) -> str:
    return (f"{percent_change(verdict.expected)[0]} expected over the next sessions, "
            f"from {verdict.predictions} prediction{'' if verdict.predictions == 1 else 's'}")


def verdict_chips(event: CalendarEvent, outlook: Outlook) -> html.Div | None:
    """What the predictions suggest for the companies of an event."""
    clear = [verdict for verdict in event.verdicts if verdict.action != WAIT]
    if not clear:
        # Said only for a single company; for many, silence says the same
        return (html.Div("Predictions: no clear direction", className="small text-muted")
                if event.verdicts and len(event.companies) == 1 else None)
    named = event.kind != "earnings"  # a report names its only company already
    return html.Div([
        *(html.Span([direction_icon("up" if verdict.action == BUY else "down"),
                     f" {verdict.name if named else 'Predictions'}: {outlook.word(verdict.action)}"],
                    className=f"cal-verdict {verdict.action}" if outlook.proven else "cal-verdict", title=_expected(verdict))
          for verdict in clear[:_VERDICTS_PER_EVENT]),
        html.Small(f"+{len(clear) - _VERDICTS_PER_EVENT} more", className="text-muted")
        if len(clear) > _VERDICTS_PER_EVENT else None,
    ], className="cal-verdicts")


def event_row(event: CalendarEvent, numbers: Iterator[int], outlook: Outlook = Outlook()) -> html.Div:
    """``numbers`` keeps the chart buttons of one company apart."""
    url = public_web_link(event.link)
    title = html.A(event.title, href=url, target="_blank", rel="noopener noreferrer") if url else event.title
    if event.kind == "earnings":
        companies = chart_link(f"calendar-{next(numbers)}", *event.companies[0])
    else:
        companies = company_logos(list(event.companies)) if event.companies else None
    chips = verdict_chips(event, outlook)
    if event.kind != "earnings" and event.verdicts and all(verdict.action != WAIT for verdict in event.verdicts) and (
            len(event.verdicts) == len(event.companies)):
        companies = None  # the recommendations name all of them
    return html.Div([
        html.Span(_kind_icon(event.kind), title=KINDS[event.kind][1], className="cal-badge"),
        html.Span(f"{local_time(event.at):%H:%M}" if event.at else "All day", className="cal-time"),
        html.Div([
            html.Div(title, className="cal-title"),
            html.Div(event.detail, className=f"small {event.tone or 'text-muted'}") if event.detail else None,
            html.Div([html.Strong("Not a signal: "), "only a date in the plan of this strategy. Nothing to do unless you follow it."],
                     className="cal-advice") if event.kind == "strategy" else None,
            html.Div([html.Strong("Check first: "), "the Trade tab shows whether this rule did better than the average in our "
                      "test. Only then does it name an amount."], className="cal-advice")
            if event.kind == "signal" and event.strategy_id else None,
            companies,
            chips,
            score_note(event, outlook),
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
                       html.Small(f"{event.day:%a %d %b}, {distance(event.day, today)}")]),
        ], id={"type": "calendar-jump", "kind": event.kind, "day": event.day.isoformat()}, n_clicks=0,
           className="cal-next", title=f"Next of {KINDS[event.kind][1].lower()}: {event.title}")
        for event in events
    ], className="cal-next-row")


def _hit_rate(outlook: Outlook) -> str:
    count, rate, _ = outlook.hits
    if count < MIN_SCORED or rate is None:
        return f"Too few predictions have ended to judge them ({count} of {MIN_SCORED}). {waiting_time(outlook.judged)}"
    text = f"{rate:.0%} of the last {count:,} predictions of a rise or fall were right"
    return f"{text}, no better than the yardstick, so they are no reason to trade." if outlook.failing else f"{text}."


def _score_text(score: Score, calm: bool = False) -> tuple[str, str]:
    """Hit rate and its color; no number while it would be chance."""
    if not score.judged(calm):
        return "too few to judge", "text-muted"
    return f"{score.rate:.0%}", "text-danger" if score.failing else "text-success"


def score_note(event: CalendarEvent, outlook: Outlook) -> html.Div | None:
    """How predictions did around earlier events of this kind."""
    score = outlook.score_of(event)
    if score is None or not score.judged():
        return None
    text, tone = _score_text(score)
    return html.Div(["Predictions around such events: ", html.Span(f"{text} right", className=tone),
                     f", {yardstick(score.always_up)} is the yardstick"], className="small text-muted",
                    title=f"{score.count:,} predictions around {score.events} events")


def scores_part(outlook: Outlook) -> html.Details | None:
    """Hit rates around every kind of event next to those without any."""
    if not outlook.around:
        return None
    rows = []
    for kind in sorted(outlook.around, key=lambda kind: (kind == CALM, kind)):
        score, calm = outlook.around[kind], kind == CALM
        text, tone = _score_text(score, calm)
        about = f"{score.count:,} predictions" + ("" if calm else f", {counted(score.events, 'event')}")
        rows.append(html.Div([
            html.Span([kind, html.Small(about, className="text-muted d-block")]),
            html.Span([html.Strong(text, className=tone),
                       html.Small(f"all rising: {score.always_up:.0%}", className="text-muted d-block")
                       if score.judged(calm) else None], className="text-end"),
        ], className="kv-row"))
    return html.Details([
        html.Summary("Right around events"), *rows,
        html.Small(f"1 and 5 day predictions of a rise or fall in the last {DAYS} days, by what happened before they ended. "
                   "Green beats a coin toss and buying everything. Predictions around one event share its outcome, so "
                   "a lead can still be luck.", className="text-muted"),
    ], className="cal-routines")


def event_rows(events: list[CalendarEvent], numbers: Iterator[int], outlook: Outlook) -> list:
    """Rows of a day, with many strategies folded up below the other events."""
    planned = [event for event in events if event.kind == "strategy"]
    if len(planned) <= _STRATEGIES_SHOWN:
        return [event_row(event, numbers, outlook) for event in events]
    others = [event_row(event, numbers, outlook) for event in events if event.kind != "strategy"]
    return [*others, html.Details([html.Summary(f"{len(planned)} strategies"),
                                   *(event_row(event, numbers, outlook) for event in planned)],
                                  open=not others, className="cal-routines")]


def what_to_do(outlook: Outlook) -> html.Div:
    """The conclusion from the predictions, above everything else of a day."""
    if outlook.proven:
        return html.Div([html.Strong("What to do: "), "see the Trade tab for what fits your money and limits."],
                        className="cal-advice")
    return html.Div([html.Strong("What to do: nothing. "), "Do not buy or sell because of these predictions."],
                    className="cal-advice")


def outlook_part(outlook: Outlook, day: date, today: date, symbols=None, regions=()) -> html.Div | None:
    """The strongest recommendations, for the days the predictions reach."""
    if not outlook.reaches(day, today):
        return None
    sides = [(action, outlook.strongest(action, symbols, regions)) for action in (BUY, SELL)]
    if not any(verdicts for _, verdicts in sides):
        return None
    return html.Div([
        html.H6("What the predictions suggest"),
        *(html.Div([
            html.Div([direction_icon("up" if action == BUY else "down"),
                      f" {outlook.word(action).capitalize()} ({len(verdicts)})"], className="small text-muted"),
            *(html.Div([html.Span(verdict.name),
                        html.Strong(percent_change(verdict.expected)[0], className=percent_change(verdict.expected)[1])],
                       className="kv-row", title=_expected(verdict)) for verdict in verdicts[:_STRONGEST]),
        ], className="cal-side") for action, verdicts in sides if verdicts),
        html.Small(_hit_rate(outlook), className="text-muted" if outlook.proven else "text-warning"),
        scores_part(outlook),
    ], className="cal-outlook")


def day_panel(events: list[CalendarEvent], selected: date, today: date, outlook: Outlook = Outlook(),
              suggestions: html.Div | None = None) -> html.Div:
    """The selected day next to the month."""
    numbers = count()
    chosen = sorted((event for event in events if event.day == selected), key=_time_of)
    special = event_rows([event for event in chosen if not event.routine], numbers, outlook)
    routine = [event_row(event, numbers, outlook) for event in chosen if event.routine]
    return html.Div([
        html.Div([html.H6(_day_name(selected, today)),
                  _open_button("Open day", DAY, selected, "panel", "cal-crumb small", "Show this day with its times")],
                 className="cal-panel-head"),
        what_to_do(outlook) if suggestions else None,
        *(special or ([] if routine else [note("No events on this day with these filters.")])),
        html.Details([html.Summary(f"{len(routine)} daily times"), *routine], open=not special,
                     className="cal-routines") if routine else None,
        suggestions,
    ], className="cal-panel")


def _time_of(event: CalendarEvent) -> tuple:
    return (event.at is not None, event.at.timestamp() if event.at else 0, event.title)


def timeline(events: list[CalendarEvent], day: date, now: datetime, outlook: Outlook = Outlook()) -> html.Div | None:
    """Everything that lasts from one time of the day to another, as bars below each other."""
    spans = sorted((event for event in events if event.at and event.until), key=_time_of)
    if not spans:
        return None
    # Full hours around all bars, without leaving the day
    first = max(min(event.at for event in spans), day_start(day))
    last = min(max(event.until for event in spans), day_end(day))
    start = local_time(first).replace(minute=0, second=0, microsecond=0)
    hours = max(int(-(-(last - start).total_seconds() // 3600)), 1)

    def place(moment: datetime) -> float:
        return min(max((moment - start).total_seconds() / 36 / hours, 0), 100)

    every = 1 if hours <= 8 else 3
    marks = [html.Span(f"{start + timedelta(hours=hour):%H}", style={"left": f"{100 * hour / hours:.2f}%"})
             for hour in range(0, hours, every)]
    # In steps of five minutes: a new position reloads the whole view
    clock = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    line = (html.Span(className="cal-now", title="Now", style={"left": f"{place(clock):.2f}%"})
            if start <= clock <= start + timedelta(hours=hours) else None)

    def row(event: CalendarEvent) -> html.Details:
        times = f"{local_time(event.at):%H:%M} to {local_time(event.until):%H:%M}"
        names = ", ".join(short_name(name) for _, name in event.companies)
        left, right = place(event.at), place(event.until)
        kind = "strategy" if event.strategy_id else "day_trading"
        return html.Details([
            html.Summary([
                html.Span([_held_icon(event), f"{event.title}: {names}" if names else event.title], className="cal-span-name"),
                html.Span([html.Span(className=f"cal-bar cal-{kind}",
                                     style={"left": f"{left:.2f}%", "width": f"{max(right - left, 0.6):.2f}%"}), line],
                          className="cal-track", style={"backgroundSize": f"{100 / hours:.4f}% 100%"}),
            ], title=", ".join(filter(None, (event.title, names, times)))),
            html.Div(f"{times}. {event.detail}", className="small text-muted"),
            _strategy_summary(event),
            html.Div(f"Companies: {names}", className="small") if names else None,
            verdict_chips(event, outlook),
        ], className="cal-span")

    return html.Div([html.Div([html.Span(className="cal-span-name"), html.Span(marks, className="cal-hours")],
                              className="cal-span-head"), *map(row, spans)], className="cal-timeline")


def _strategy_summary(event: CalendarEvent) -> html.Div | None:
    if not event.strategy_id:
        return None
    return html.Div(load_strategies()[event.strategy_id].summary, className="small")


def day_view(events: list[CalendarEvent], day: date, today: date, now: datetime, outlook: Outlook,
             suggestions: html.Div | None) -> html.Div:
    numbers = count()
    chosen = [event for event in events if event.day == day]
    bars = timeline(chosen, day, now, outlook)
    others = sorted((event for event in chosen if not (event.at and event.until)), key=_time_of)
    first = event_rows(others, numbers, outlook)
    content = html.Div([
        html.H6(_day_name(day, today)),
        *(first or [note("No events on this day with these filters." if bars is None else "Nothing special on this day.")]),
    ])
    if bars is None and suggestions is None:
        return content
    return html.Div([what_to_do(outlook) if suggestions else None, dbc.Row([
        dbc.Col([html.H6("Times of the day"), bars,
                 note("Trading hours, and for each strategy the time from the first entry to the last exit, by your clock. "
                      "Click a line for details.")] if bars else suggestions, lg=7),
        dbc.Col([suggestions if bars else None, content], lg=5),
    ], className="row-gap-3")])


def week_view(events: list[CalendarEvent], selected: date, today: date) -> html.Div:
    start, _ = shown_range(WEEK, selected)
    by_day = _by_day(events)
    columns = []
    for day in (start + timedelta(days=offset) for offset in range(7)):
        classes = ["cal-column", "weekend" if day.weekday() > 4 else "", "today" if day == today else "",
                   "selected" if day == selected else ""]
        lines = [html.Span([html.Small(f"{local_time(event.at):%H:%M}", className="cal-week-time")
                            if event and event.at else None, line],
                           className=f"cal-week-event {'cal-' + event.kind if event else 'cal-summed'}")
                 for event, line in _entries(sorted(by_day.get(day, []), key=_time_of), _STRATEGIES_SHOWN)]
        columns.append(_open_button(
            [html.Span([html.Span(f"{day:%a}"), html.Span(day.day, className="cal-number")], className="cal-column-head"),
             *lines], DAY, day, "week", " ".join(filter(None, classes)), f"Open {day:%A, %d %B}"))
    return html.Div(columns, className="cal-week")


def _year_day(day: date, events: list[CalendarEvent], selected: date, today: date) -> html.Button:
    kinds = list(dict.fromkeys(event.kind for event in events))
    title = f"{day:%A, %d %B}" + "".join(f"\n{event.title}" for event in events[:8]) + (
        f"\nand {len(events) - 8} more" if len(events) > 8 else "")
    return _open_button(
        [html.Span(day.day), html.Span([html.Span(className=f"cal-dot cal-{kind}") for kind in kinds[:_DOTS_PER_DAY]],
                                       className="cal-dots")],
        DAY, day, "year", "cal-year-day" + (" today" if day == today else "") + (" weekend" if day.weekday() > 4 else "")
        + (" selected" if day == selected else ""), title)


def year_view(events: list[CalendarEvent], selected: date, today: date) -> html.Div:
    """Twelve small months; dots name the most important kinds of each day."""
    by_day = _by_day([event for event in events if not event.routine])
    months = []
    for month in range(1, 13):
        first, last = month_range(date(selected.year, month, 1))
        days = [first + timedelta(days=offset) for offset in range(last.day)]
        number = sum(len(by_day.get(day, [])) for day in days)
        opened = next((day for day in (selected, today) if first <= day <= last), first)
        months.append(html.Section([
            html.Div([_open_button(f"{first:%B}", MONTH, opened,
                                   "year", "cal-crumb", "Show this month"),
                      html.Small(f"{number:,}", className="text-muted", title="Events in this month")], className="cal-year-head"),
            html.Div([*(html.Span(name[0], className="cal-year-name") for name in _WEEKDAYS),
                      *(html.Span() for _ in range(first.weekday())),
                      *(_year_day(day, by_day.get(day, []), selected, today) for day in days)], className="cal-year-grid"),
        ], id={"type": "calendar-month", "day": opened.isoformat()}, className="cal-year-month"))
    return html.Div([html.Div(months, className="cal-year"),
                     note("Without news, trading hours and what strategies do every day or week.")])


def event_list(events: list[CalendarEvent], today: date, outlook: Outlook = Outlook()) -> html.Div:
    numbers = count()
    if not events:
        return html.Div(note("No events in this month with these filters."))

    def routine(day: date, number: int) -> html.Button | None:
        return _open_button(f"{number} daily times", DAY, day, "list", "cal-crumb small", "Show this day with its times") if number else None

    return html.Div([
        html.Section([
            html.H6(_day_name(day, today), className="text-info" if day == today else None),
            *event_rows(sorted((event for event in items if not event.routine), key=_time_of), numbers, outlook),
            routine(day, sum(event.routine for event in items)),
        ], className="cal-section", **{"data-day": day.isoformat()}) for day, items in _by_day(events).items()
    ])


def coverage_note(selected: date, kinds: list[str], view: str = MONTH) -> html.P | None:
    """Says so if the dates of central banks and economic data are not known for the whole period."""
    start, end = economic_coverage()
    first, last = shown_range(view, selected)
    if not {"central_bank", "economy"} & set(kinds) or start <= first and last <= end:
        return None
    return note(f"Dates of central banks and economic data are only known from {start:%B %Y} to {end:%B %Y}.")


def hidden_strategies(strategies: Collection[str], kinds: Collection[str]) -> html.Div | None:
    """Why chosen strategies can be missing: their kind is switched off, or they wait for a signal."""
    notes = []
    for name in strategies:
        title = load_strategies()[name].name
        wanted = "day_trading" if name in INTRADAY else "strategy" if name in dated() else "signal"
        if wanted not in kinds:
            notes.append(f"{title} is hidden: \u201c{KINDS[wanted][1]}\u201d is switched off or not part of this view.")
        elif wanted == "signal":
            notes.append(f"{title} has no fixed dates. It appears on the next session once \u201cCheck signals\u201d "
                         "in the Strategies tab finds something to trade.")
    return html.Div([html.Div([icon("info", "me-1"), text]) for text in notes], className="small text-warning mb-2") if notes else None


def calendar_view(view: str, events: list[CalendarEvent], selected: date, now: datetime, kinds: list[str],
                  coming: list[CalendarEvent], outlook: Outlook, suggestions: html.Div | None = None,
                  hint: html.Div | None = None) -> html.Div:
    """``suggestions``: see :func:`outlook_part`; ``hint``: see :func:`hidden_strategies`."""
    today = local_time(now).date()
    if view == DAY:
        content = day_view(events, selected, today, now, outlook, suggestions)
    elif view == WEEK:
        content = week_view(events, selected, today)
    elif view == YEAR:
        content = year_view(events, selected, today)
    elif view == LIST:
        content = event_list(events, today, outlook)
    else:
        content = dbc.Row([
            dbc.Col(month_grid(events, selected, today), lg=8, xxl=9),
            dbc.Col(day_panel(events, selected, today, outlook, suggestions), lg=4, xxl=3),
        ], className="row-gap-3")
    # assets/calendar_zoom.js reads the view and the day from here
    content = html.Div(content, className="cal-content", **{"data-view": view, "data-day": selected.isoformat()})
    return html.Div([hint, next_row(coming, today), content, coverage_note(selected, kinds, view)])
