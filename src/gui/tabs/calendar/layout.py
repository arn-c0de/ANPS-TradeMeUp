"""Calendar tab: layout."""
import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.tabs.calendar.kinds import KINDS
from src.gui.utils.icons import icon, icon_text
from src.services.event_calendar import ASIA, EUROPE, US

REGION_OPTIONS = [{"label": "United States", "value": US}, {"label": "Europe", "value": EUROPE},
                  {"label": "Asia-Pacific", "value": ASIA}]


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
        dcc.Store(id="calendar-day"),  # selected ISO day; empty means today
        dbc.Card([
            dbc.CardHeader([
                html.Div([
                    _step("chevron-left", "Previous month", "calendar-previous"),
                    _step("chevron-right", "Next month", "calendar-next"),
                    dbc.Button("Today", id="calendar-today", color="secondary", outline=True, size="sm", n_clicks=0),
                    html.H5(id="calendar-title", className="ms-2", **{"aria-live": "polite"}),
                ], className="card-tools"),
                html.Div([
                    html.Span(id="calendar-status", className="text-muted small"),
                    _choice(dbc.RadioItems, id="calendar-view", value="month", className="cal-choice", options=[
                        {"label": icon_text("calendar-days", "Month"), "value": "month"},
                        {"label": icon_text("list", "List"), "value": "list"},
                    ]),
                    dbc.Button(icon_text("download", "Export"), id="calendar-export", color="secondary", outline=True,
                               size="sm", n_clicks=0,
                               title="The next 12 months with these filters as a file for other calendars, without "
                                     "news and predictions"),
                    dcc.Download(id="calendar-download"),
                ], className="card-tools"),
            ]),
            dbc.CardBody([
                _choice(dbc.Checklist, id="calendar-kinds", value=list(KINDS), className="cal-choice mb-2",
                        options=kind_options()),
                dbc.Row([
                    dbc.Col([
                        dbc.Label("Company", html_for="calendar-companies"),
                        dcc.Dropdown(id="calendar-companies", multi=True, placeholder="All companies..."),
                    ], md=5),
                    dbc.Col([
                        dbc.Label("Region", html_for="calendar-regions"),
                        dcc.Dropdown(id="calendar-regions", options=REGION_OPTIONS, multi=True,
                                     placeholder="All regions..."),
                    ], md=3),
                    dbc.Col([
                        dbc.Label("Search", html_for="calendar-search"),
                        dbc.Input(id="calendar-search", type="text", debounce=400, placeholder="Search events..."),
                    ], md=True),
                    dbc.Col(dbc.Switch(id="calendar-holdings", label="Only my holdings", value=False, className="mb-1"),
                            md="auto", className="d-flex align-items-end"),
                    dbc.Col(dbc.Button(icon_text("x", "Reset"), id="calendar-reset", color="secondary", outline=True,
                                       size="sm", n_clicks=0, title="Show everything again"),
                            md="auto", className="d-flex align-items-end"),
                ]),
            ], className="filter-bar"),
            dbc.CardBody(html.Div(id="calendar-body", className="load-area")),
        ]),
    ], fluid=True)
