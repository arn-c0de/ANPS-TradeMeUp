"""Trade tab: layout. Limits, money and fees come from the fields of the Portfolio tab."""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.tabs.portfolio.layout import _card, _field, _number, _saved
from src.gui.utils.icons import icon_text
from src.gui.utils.key_figures import key_figure_row
from src.services.day_trading import DAY_RISK


def create_layout() -> html.Div:
    return html.Div([
        dcc.Store(id="trade-signals-started"),
        dbc.Container([
            html.Div(id="trade-session", className="page-bar text-muted small"),
            key_figure_row("trade-figures"),
            _card("coins", "To do now", dbc.CardBody(html.Div(id="trade-orders", className="load-area"))),
            _card("clock", "Day trades", [
                dbc.CardBody(dbc.Row(_field("Risk per day trade (%)", _number(
                    "trade-day-risk", value=DAY_RISK * 100, debounce=0.6, **_saved(),
                ), width=6, md=2, title="What you lose of your holdings and money if the stop is reached."),
                    className="g-2"), className="filter-bar"),
                dbc.CardBody(html.Div(id="trade-day", className="load-area")),
            ]),
            _card("lightbulb", "Signals of the strategies",
                  dbc.CardBody(html.Div(id="trade-strategies", className="load-area")),
                  html.Div(dbc.Button(icon_text("refresh-cw", "Check signals"), id="trade-signals-run", n_clicks=0,
                                      color="primary", size="sm",
                                      title="What the rules say after the last close, for large US stocks"),
                           className="card-tools")),
            _card("calendar-days", "Timetable of the session",
                  dbc.CardBody(html.Div(id="trade-times", className="load-area")),
                  html.Div(dbc.Switch(id="trade-times-all", label="Also with weak evidence", value=False, **_saved()),
                           className="card-tools")),
        ], fluid=True),
    ])
