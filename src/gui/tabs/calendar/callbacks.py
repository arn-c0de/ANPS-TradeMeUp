"""Calendar tab: callbacks."""
from collections import Counter
from datetime import date, timedelta

from dash import ALL, Input, Output, State, ctx, dcc
from dash.exceptions import PreventUpdate

from src.gui.tabs.calendar.data import Filters, load_events, next_events
from src.gui.tabs.calendar.export import EXPORTED, EXPORTED_DAYS, to_ics
from src.gui.tabs.calendar.kinds import KINDS
from src.gui.tabs.calendar.layout import kind_options
from src.gui.tabs.calendar.views import calendar_view, grid_range, month_range
from src.gui.tabs.dashboard_overview import note
from src.gui.tabs.news import get_company_options
from src.gui.tabs.portfolio.news import held_securities
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.key_figures import counted
from src.gui.utils.ticks import live_callback, tab_tick
from src.gui.utils.time_format import local_time
from src.models.database import engine, utc_now


def other_month(day: date, forward: bool, today: date) -> date:
    """Day to select in the next or previous month: today if it is in there, or the first."""
    first, last = month_range(day)
    first = last + timedelta(days=1) if forward else (first - timedelta(days=1)).replace(day=1)
    return today if (today.year, today.month) == (first.year, first.month) else first


def _filters(kinds, companies, regions, search, only_holdings) -> Filters:
    return Filters(kinds or [], companies or [], regions or [], search or "", bool(only_holdings))


def register_callbacks(app) -> None:
    @app.callback(
        Output("calendar-day", "data"),
        Input("calendar-previous", "n_clicks"),
        Input("calendar-next", "n_clicks"),
        Input("calendar-today", "n_clicks"),
        Input({"type": "calendar-cell", "day": ALL}, "n_clicks"),
        Input({"type": "calendar-jump", "kind": ALL, "day": ALL}, "n_clicks"),
        State("calendar-day", "data"),
        prevent_initial_call=True,
    )
    @safe_callback()
    def select_day(_previous, _next, _today, _cells, _jumps, selected):
        # A refresh adds new cells, which also triggers this callback
        if not ctx.triggered_id or not ctx.triggered[0]["value"]:
            raise PreventUpdate
        if ctx.triggered_id == "calendar-today":
            return None
        if isinstance(ctx.triggered_id, dict):
            return ctx.triggered_id["day"]
        today = local_time(utc_now()).date()
        day = date.fromisoformat(selected) if selected else today
        return other_month(day, ctx.triggered_id == "calendar-next", today).isoformat()

    @live_callback(
        app,
        [Output("calendar-body", "children"), Output("calendar-title", "children"),
         Output("calendar-status", "children"), Output("calendar-kinds", "options"),
         Output("calendar-export", "disabled")],
        [tab_tick("calendar"), Input("calendar-day", "data"), Input("calendar-view", "value"),
         Input("calendar-kinds", "value"), Input("calendar-companies", "value"), Input("calendar-regions", "value"),
         Input("calendar-search", "value"), Input("calendar-holdings", "value")],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=(note("Could not be loaded."), "Calendar", "", kind_options(), True), log_traceback=False)
    def update_calendar(_tick, selected, view, kinds, companies, regions, search, only_holdings):
        now = utc_now()
        today = local_time(now).date()
        day = date.fromisoformat(selected) if selected else today
        start, end = month_range(day) if view == "list" else grid_range(day)
        filters = _filters(kinds, companies, regions, search, only_holdings)
        events, loading = load_events(start, end, now, filters)
        first, last = month_range(day)
        numbers = Counter(dict.fromkeys(filters.kinds, 0))
        numbers.update(event.kind for event in events if first <= event.day <= last)
        status = counted(numbers.total(), "event")
        if loading:
            status += f", loading the report dates of {loading} {'company' if loading == 1 else 'companies'}"
        content = calendar_view(view, events, day, today, filters.kinds, next_events(now, filters))
        return content, f"{day:%B %Y}", status, kind_options(numbers), not EXPORTED & set(filters.kinds)

    @app.callback(
        Output("calendar-kinds", "value"), Output("calendar-companies", "value"), Output("calendar-regions", "value"),
        Output("calendar-search", "value"), Output("calendar-holdings", "value"),
        Input("calendar-reset", "n_clicks"), prevent_initial_call=True,
    )
    def reset_filters(clicks):
        if not clicks:
            raise PreventUpdate
        return list(KINDS), None, None, "", False

    @app.callback(
        Output("calendar-download", "data"), Input("calendar-export", "n_clicks"),
        State("calendar-kinds", "value"), State("calendar-companies", "value"), State("calendar-regions", "value"),
        State("calendar-search", "value"), State("calendar-holdings", "value"),
        prevent_initial_call=True,
    )
    @safe_callback(log_traceback=False)
    def export_events(clicks, kinds, companies, regions, search, only_holdings):
        if not clicks:
            raise PreventUpdate
        now = utc_now()
        today = local_time(now).date()
        filters = _filters(EXPORTED & set(kinds or []), companies, regions, search, only_holdings)
        events, _ = load_events(today, today + timedelta(days=EXPORTED_DAYS), now, filters)
        return dcc.send_string(to_ics(events, now), f"trademeup_calendar_{today}.ics", type="text/calendar")

    @live_callback(app, Output("calendar-companies", "options"), tab_tick("calendar"), prevent_initial_call=True)
    @safe_callback(log_traceback=False)
    def update_companies(_tick):
        options = get_company_options(engine)
        known = {option["value"] for option in options}
        held = {holding.ticker: holding.name for holding in held_securities()}
        return [{"label": f"{name} ({symbol})", "value": symbol} for symbol, name in held.items()
                if symbol not in known] + options
