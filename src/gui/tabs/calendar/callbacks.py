"""Calendar tab: callbacks."""
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, dcc, no_update
from dash.exceptions import PreventUpdate

from src.gui.tabs.calendar.data import Filters, load_events, load_scores, next_events, symbols_of
from src.gui.tabs.calendar.export import EXPORTED, EXPORTED_DAYS, to_ics
from src.gui.tabs.calendar.kinds import KINDS, PRESETS
from src.gui.tabs.calendar.layout import ACTION_OPTIONS, REGION_OPTIONS, kind_options
from src.gui.tabs.calendar.recommendations import load_outlook
from src.gui.tabs.calendar.reminders import reminders_json
from src.gui.tabs.calendar.views import (
    DAY,
    MONTH,
    NOT_IN_YEAR,
    YEAR,
    calendar_view,
    grid_range,
    hidden_strategies,
    outlook_part,
    period_title,
    shown_range,
    step,
)
from src.gui.tabs.dashboard_overview import note
from src.gui.tabs.news import get_company_options
from src.gui.tabs.portfolio.news import held_securities
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.icons import icon
from src.gui.utils.key_figures import counted
from src.gui.utils.ticks import live_callback, tab_tick
from src.gui.utils.time_format import local_time
from src.models.database import engine, utc_now
from src.strategies.catalog import load_strategies

# Component of each filter, in the order of ``_filters()``, and its value when nothing is filtered
_DEFAULTS = {
    "calendar-kinds": list(KINDS), "calendar-companies": None, "calendar-regions": None, "calendar-search": "",
    "calendar-holdings": False, "calendar-strategies": None, "calendar-actions": None,
}
# Phones and low windows start without the filters, others with them; the choice is remembered on wide screens
_SHOW_FILTERS = """
(clicks, classes) => {
    const names = new Set(classes.split(' ')), wide = window.matchMedia('(min-width: 768px)').matches;
    if (clicks) {
        const name = wide ? 'closed' : 'open';
        if (!names.delete(name)) names.add(name);
        if (wide) localStorage.setItem('calendar-filters', names.has('closed') ? 'closed' : 'open');
    } else if ((localStorage.getItem('calendar-filters') || (window.innerHeight < 800 ? 'closed' : 'open')) === 'closed') {
        names.add('closed');
    }
    return [...names].join(' ');
}
"""
_YEARS = range(2000, 2101)  # a date typed into the field is incomplete until its year is


def _filters(kinds, companies, regions, search, only_holdings, strategies, actions) -> Filters:
    return Filters(kinds or [], companies or [], regions or [], search or "", bool(only_holdings),
                   strategies or [], actions or [])


def active_filters(filters: Filters) -> list[tuple[str, str]]:
    """(component, text) of every filter that hides something."""
    def chosen(options: list[dict], values) -> str:
        return ", ".join(option["label"] for option in options if option["value"] in values)

    hidden = [name for kind, (_, name) in KINDS.items() if kind not in filters.kinds]
    texts = {
        "calendar-kinds": f"{len(KINDS) - len(hidden)} of {len(KINDS)} kinds" if hidden else "",
        "calendar-companies": ", ".join(filters.companies),
        "calendar-strategies": ", ".join(load_strategies()[name].name for name in filters.strategies),
        "calendar-actions": chosen(ACTION_OPTIONS, filters.actions),
        "calendar-regions": chosen(REGION_OPTIONS, filters.regions),
        "calendar-search": f"\u201c{filters.search}\u201d" if filters.search.strip() else "",
        "calendar-holdings": "Only my holdings" if filters.only_holdings else "",
    }
    return [(component, text) for component, text in texts.items() if text]


def _chips(filters: Filters) -> list[dbc.Button]:
    return [dbc.Button([text, icon("x", "ms-1")], id={"type": "calendar-clear", "filter": component}, color="primary",
                       outline=True, size="sm", n_clicks=0, title="Remove this filter")
            for component, text in active_filters(filters)]


def register_callbacks(app) -> None:
    app.clientside_callback(
        _SHOW_FILTERS, Output("calendar-filters", "className"), Input("calendar-more", "n_clicks"),
        State("calendar-filters", "className"),
    )

    app.clientside_callback(
        f"view => [view === '{YEAR}', view === '{DAY}']",
        Output("calendar-zoom-out", "disabled"), Output("calendar-zoom-in", "disabled"), Input("calendar-view", "value"),
    )

    @app.callback(
        Output("calendar-day", "data"), Output("calendar-view", "value"), Output("calendar-goto", "value"),
        Input("calendar-previous", "n_clicks"),
        Input("calendar-next", "n_clicks"),
        Input("calendar-today", "n_clicks"),
        Input("calendar-goto", "value"),
        Input("calendar-zoom", "data"),
        Input({"type": "calendar-cell", "day": ALL}, "n_clicks"),
        Input({"type": "calendar-jump", "kind": ALL, "day": ALL}, "n_clicks"),
        Input({"type": "calendar-open", "view": ALL, "day": ALL, "place": ALL}, "n_clicks"),
        State("calendar-day", "data"), State("calendar-view", "value"),
        prevent_initial_call=True,
    )
    @safe_callback()
    def navigate(_previous, _next, _today, goto, zoom, _cells, _jumps, _opens, selected, view):
        # A refresh adds new cells, which also triggers this callback
        source = ctx.triggered_id
        if not source or not ctx.triggered[0]["value"]:
            raise PreventUpdate
        if source == "calendar-goto":
            day = date.fromisoformat(goto)
            if day.year not in _YEARS or goto == selected:
                raise PreventUpdate
            return goto, DAY if view == YEAR else no_update, no_update
        if source == "calendar-today":
            return None, no_update, None
        if isinstance(source, dict):
            # A year has no place for the day itself
            other = source["view"] if "view" in source else DAY if view == YEAR else no_update
            return source["day"], other, source["day"]
        today = local_time(utc_now()).date()
        if source == "calendar-zoom":
            # Without a day the calendar follows the date, also after midnight
            day = None if zoom["day"] == today.isoformat() else zoom["day"]
            return day, zoom["view"], day
        day = date.fromisoformat(selected) if selected else today
        day = step(view or MONTH, day, source == "calendar-next", today).isoformat()
        return day, no_update, day

    @live_callback(
        app,
        [Output("calendar-body", "children"), Output("calendar-title", "children"),
         Output("calendar-status", "children"), Output("calendar-kinds", "options"),
         Output("calendar-export", "disabled"), Output("calendar-active", "children"),
         Output("calendar-reset", "disabled")],
        [tab_tick("calendar"), Input("calendar-day", "data"), Input("calendar-view", "value"),
         *(Input(component, "value") for component in _DEFAULTS)],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=(note("Could not be loaded."), "Calendar", "", kind_options(), True, [], False),
                   log_traceback=False)
    def update_calendar(_tick, selected, view, *values):
        now, view = utc_now(), view or MONTH
        today = local_time(now).date()
        day = date.fromisoformat(selected) if selected else today
        first, last = shown_range(view, day)
        start, end = grid_range(day) if view == MONTH else (first, last)
        filters = _filters(*values)
        kinds = set(filters.kinds) - (NOT_IN_YEAR if view == YEAR else set())
        holdings = held_securities()
        held = symbols_of(holdings)
        outlook = replace(load_outlook(held), around=load_scores())
        events, loading = load_events(start, end, now, _filters(kinds, *values[1:]), outlook, holdings)
        numbers = Counter(dict.fromkeys(kinds, 0))
        numbers.update(event.kind for event in events if first <= event.day <= last)
        status = counted(numbers.total(), "event")
        if loading:
            status += f", loading the report dates of {loading} {'company' if loading == 1 else 'companies'}"
        # The suggestions follow the choice of companies, like the events
        symbols = set(filters.companies) or None
        if filters.only_holdings:
            symbols = held & symbols if symbols else held
        suggestions = outlook_part(outlook, day, today, symbols, filters.regions) if "signal" in kinds else None
        content = calendar_view(view, events, day, now, filters.kinds, next_events(now, filters, outlook, holdings), outlook,
                                suggestions, hidden_strategies(filters.strategies, kinds))
        chips = _chips(filters)
        return (content, period_title(view, day), status, kind_options(numbers), not EXPORTED & set(filters.kinds),
                chips, not chips)

    @app.callback(
        *(Output(component, "value") for component in _DEFAULTS),
        Input("calendar-reset", "n_clicks"), Input({"type": "calendar-clear", "filter": ALL}, "n_clicks"),
        Input({"type": "calendar-preset", "name": ALL}, "n_clicks"), prevent_initial_call=True,
    )
    def set_filters(_reset, _clear, _presets):
        source = ctx.triggered_id
        if not source or not ctx.triggered[0]["value"]:  # new chips trigger this as well
            raise PreventUpdate
        if source == "calendar-reset":
            return tuple(_DEFAULTS.values())
        if "name" in source:
            return list(PRESETS[source["name"]][1]), *[no_update] * (len(_DEFAULTS) - 1)
        return tuple(value if component == source["filter"] else no_update for component, value in _DEFAULTS.items())

    @app.callback(Output("calendar-reminders", "children"), Input("calendar-reminders-interval", "n_intervals"))
    @safe_callback(log_traceback=False)
    def update_reminders(_ticks):
        return reminders_json(utc_now(), held_securities())

    @app.callback(
        Output("calendar-download", "data"), Input("calendar-export", "n_clicks"),
        *(State(component, "value") for component in _DEFAULTS),
        prevent_initial_call=True,
    )
    @safe_callback(log_traceback=False)
    def export_events(clicks, kinds, *values):
        if not clicks:
            raise PreventUpdate
        now = utc_now()
        today = local_time(now).date()
        events, _ = load_events(today, today + timedelta(days=EXPORTED_DAYS), now,
                                _filters(EXPORTED & set(kinds or []), *values))
        return dcc.send_string(to_ics(events, now), f"trademeup_calendar_{today}.ics", type="text/calendar")

    @live_callback(app, Output("calendar-companies", "options"), tab_tick("calendar"), prevent_initial_call=True)
    @safe_callback(log_traceback=False)
    def update_companies(_tick):
        options = get_company_options(engine)
        known = {option["value"] for option in options}
        held = {holding.ticker: holding.name for holding in held_securities()}
        return [{"label": f"{name} ({symbol})", "value": symbol} for symbol, name in held.items()
                if symbol not in known] + options
