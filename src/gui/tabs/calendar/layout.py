"""Calendar tab: layout."""
import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.tabs.calendar.kinds import KINDS, PRESETS
from src.gui.tabs.calendar.recommendations import BUY, SELL
from src.gui.tabs.calendar.reminders import DEFAULT_LEAD, LEAD_OPTIONS, REFRESH_MS
from src.gui.tabs.calendar.views import MONTH, VIEWS
from src.gui.utils.filter_reset import reset_button
from src.gui.utils.icons import icon, icon_text
from src.services.event_calendar import ASIA, EUROPE, US
from src.strategies.catalog import load_strategies
from src.strategies.schedule import undated

REGION_OPTIONS = [{"label": "United States", "value": US}, {"label": "Europe", "value": EUROPE},
                  {"label": "Asia-Pacific", "value": ASIA}]
ACTION_OPTIONS = [{"label": "Buy, or may rise", "value": BUY}, {"label": "Sell, or may fall", "value": SELL}]


def strategy_options() -> list[dict]:
    """All strategies; those that can never have a date cannot be chosen."""
    without = set(undated())
    return [{"label": f"{strategy.name} ({'no dates' if name in without else strategy.category})", "value": name,
             "disabled": name in without}
            for name, strategy in sorted(load_strategies().items(), key=lambda item: (item[0] in without, item[1].name.casefold()))]


def _step(icon_name: str, label: str, button_id: str) -> dbc.Button:
    return dbc.Button(icon(icon_name), id=button_id, color="secondary", outline=True, size="sm",
                      title=label, n_clicks=0)


def _choice(component, **props):
    """Options as a row of buttons."""
    return component(inputClassName="btn-check", labelClassName="btn btn-sm btn-outline-secondary",
                     labelCheckedClassName="active", inline=True, persistence=True, persistence_type="local", **props)


def kind_options(numbers: dict[str, int] | None = None) -> list[dict]:
    """The kinds as buttons, with the number of their events in the month."""
    return [{"label": html.Span([icon_text(icon_name, label, f"cal-{kind}"),
                                 html.Span(numbers[kind], className="cal-count") if numbers and kind in numbers else None]),
             "value": kind} for kind, (icon_name, label) in KINDS.items()]


def create_layout() -> dbc.Container:
    """Create the calendar tab layout."""
    return dbc.Container([
        html.Div(id="calendar-reminders", hidden=True),
        dcc.Interval(id="calendar-reminders-interval", interval=REFRESH_MS),
        dcc.Store(id="calendar-day"),  # selected ISO day; empty means today
        dcc.Store(id="calendar-zoom"),  # view and day to show, from assets/calendar_zoom.js
        dbc.Card([
            dbc.CardHeader([
                html.Div([
                    _step("chevron-left", "Back (left arrow key)", "calendar-previous"),
                    _step("chevron-right", "Forward (right arrow key)", "calendar-next"),
                    dbc.Button("Today", id="calendar-today", color="secondary", outline=True, size="sm", n_clicks=0,
                               title="Back to today (T key)"),
                    html.Label(dbc.Input(id="calendar-goto", type="date", size="sm"), className="cal-goto",
                               title="Go to a date"),
                    html.H5(id="calendar-title", className="cal-heading", **{"aria-live": "polite"}),
                ], className="card-tools"),
                html.Div([
                    html.Span(id="calendar-status", className="text-muted small"),
                    dbc.ButtonGroup([
                        _step("zoom-out", "Zoom out (- key, or the mouse wheel over the calendar)", "calendar-zoom-out"),
                        _step("zoom-in", "Zoom in (+ key, or the mouse wheel over a month, week or day)", "calendar-zoom-in"),
                    ], className="cal-zoom"),
                    _choice(dbc.RadioItems, id="calendar-view", value=MONTH, className="cal-choice", options=[
                        {"label": icon_text(icon_name, label), "value": view, "title": f"{label} ({label[0]} key)"} for view, (icon_name, label) in VIEWS.items()]),
                    html.Label(dbc.Select(id="calendar-remind", options=LEAD_OPTIONS, value=DEFAULT_LEAD, size="sm",
                                          persistence=True, persistence_type="local"), className="cal-remind cal-extra",
                               title="Before rate decisions, economic data and reports of companies you hold, in every tab"),
                    dbc.Button(icon_text("download", "Export"), id="calendar-export", color="secondary", outline=True,
                               size="sm", n_clicks=0, className="cal-extra",
                               title="The next 12 months with these filters as a file for other calendars, without "
                                     "news, predictions, recommendations and daily times"),
                    dcc.Download(id="calendar-download"),
                ], className="card-tools"),
            ], className="cal-toolbar"),
            dbc.CardBody([
                html.Div([
                    html.Span("Show", className="text-muted small cal-show"),
                    *(dbc.Button(name, id={"type": "calendar-preset", "name": preset}, color="secondary", outline=True,
                                 size="sm", n_clicks=0) for preset, (name, _) in PRESETS.items()),
                    dbc.Switch(id="calendar-holdings", label="Only my holdings", value=False, className="ms-2"),
                    # On phones these would fill the first screen: the filters, reminders and export
                    dbc.Button([icon("funnel", "me-1"), html.Span("More", className="d-md-none"),
                                html.Span("Filters", className="d-none d-md-inline")], id="calendar-more", color="secondary",
                               outline=True, size="sm", n_clicks=0, title="Show or hide the filters"),
                    html.Div(id="calendar-active", className="cal-active"),
                    reset_button("calendar-reset"),
                ], className="card-tools cal-presets mb-2"),
                html.Div(id="calendar-filters", className="cal-filters", children=[
                    _choice(dbc.Checklist, id="calendar-kinds", value=list(KINDS), className="cal-choice mb-2",
                            options=kind_options()),
                    # Companies and the search are not remembered: they can name the own holdings
                    dbc.Row([
                        dbc.Col([
                            dbc.Label("Company", html_for="calendar-companies"),
                            dcc.Dropdown(id="calendar-companies", multi=True, placeholder="All companies..."),
                        ], md=6, xl=3),
                        dbc.Col([
                            dbc.Label("Strategy", html_for="calendar-strategies"),
                            dcc.Dropdown(id="calendar-strategies", options=strategy_options(), multi=True, persistence=True, persistence_type="local",
                                         placeholder="All strategies..."),
                        ], md=6, xl=3),
                        dbc.Col([
                            dbc.Label("Predictions say", html_for="calendar-actions"),
                            dcc.Dropdown(id="calendar-actions", options=ACTION_OPTIONS, multi=True, persistence=True, persistence_type="local", placeholder="Anything..."),
                        ], md=4, xl=2),
                        dbc.Col([
                            dbc.Label("Region", html_for="calendar-regions"),
                            dcc.Dropdown(id="calendar-regions", options=REGION_OPTIONS, multi=True, persistence=True, persistence_type="local",
                                         placeholder="All regions..."),
                        ], md=4, xl=2),
                        dbc.Col([
                            dbc.Label("Search", html_for="calendar-search"),
                            dbc.Input(id="calendar-search", type="text", debounce=400, placeholder="Search events..."),
                        ], md=4, xl=2),
                    ]),
                ]),
            ], className="filter-bar"),
            dbc.CardBody(html.Div(id="calendar-body", className="load-area"), className="cal-main"),
        ], className="cal-card"),
    ], fluid=True)
