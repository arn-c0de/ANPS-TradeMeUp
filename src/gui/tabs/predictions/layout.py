"""Predictions tab: layout."""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.utils.date_filter import date_range_picker
from src.gui.utils.filter_reset import reset_button
from src.gui.utils.icons import icon_text
from src.gui.utils.key_figures import key_figure_row
from src.gui.utils.tables import page_buttons


def create_layout():
    """Create predictions tab layout"""
    return html.Div([
        dbc.Container([
            key_figure_row("predictions-figures"),
            # Native <details>: instant, no callback
            dbc.Card(html.Details([
                html.Summary(icon_text("trophy", "Track record: when were the predictions right?"),
                             className="create-sim-summary"),
                dbc.CardBody(html.Div(id="predictions-track-record", className="load-area")),
            ], className="create-sim-details"), className="mb-3"),
            dbc.Row([
                dbc.Col([
                    dbc.Card([
                        dbc.CardHeader([
                            html.H5(icon_text("target", "Active Predictions")),
                            html.Div([reset_button("pred-reset-filters"), dbc.Button(
                                icon_text("briefcase", "My securities"), id="pred-own-securities",
                                color="secondary", size="sm", outline=True,
                                title="Show only what you hold; click again for all",
                            )], className="card-tools"),
                        ]),
                        dbc.CardBody([
                            dbc.Row([
                                dbc.Col([
                                    dbc.Label("Entity/Ticker", html_for="pred-entity-filter"),
                                    dcc.Dropdown(
                                        id="pred-entity-filter",
                                        multi=True,
                                        placeholder="All entities...",
                                        searchable=True,
                                        # Not remembered: "My securities" puts the holdings here, and
                                        # those stay in the database
                                    )
                                ], width=3),
                                dbc.Col([
                                    dbc.Label("Date Range", html_for="pred-date-filter"),
                                    date_range_picker("pred-date-filter", days=7, presets=True)
                                ], width=3),
                                dbc.Col([
                                    dbc.Label("Horizon", html_for="pred-horizon-filter"),
                                    dcc.Dropdown(
                                        id="pred-horizon-filter",
                                        options=[
                                            {'label': '1 Day (Short-term)', 'value': '1d'},
                                            {'label': '5 Days (Swing)', 'value': '5d'},
                                            {'label': '20 Days (Position)', 'value': '20d'}
                                        ],
                                        value='5d',
                                        clearable=False,
                                        persistence=True, persistence_type="local",
                                    )
                                ], width=2),
                                dbc.Col([
                                    dbc.Label("Surprise Score", html_for="pred-surprise-filter"),
                                    dcc.Dropdown(
                                        id="pred-surprise-filter",
                                        options=[
                                            {'label': 'All', 'value': 'all'},
                                            {'label': 'High (>0.7)', 'value': 'high'},
                                            {'label': 'Medium (0.4-0.7)', 'value': 'medium'},
                                            {'label': 'Low (<0.4)', 'value': 'low'}
                                        ],
                                        value='all',
                                        clearable=False,
                                        persistence=True, persistence_type="local",
                                    )
                                ], width=2),
                                dbc.Col([
                                    dbc.Label("Min Confidence", id="pred-confidence-label"),
                                    dcc.Slider(
                                        id="pred-confidence-filter",
                                        min=0, max=100, step=10, value=0,
                                        marks={i: f"{i}%" for i in range(0, 101, 50)},
                                        persistence=True, persistence_type="local",
                                    )
                                ], width=2)
                            ])
                        ], className="filter-bar"),
                        dbc.CardBody([
                            html.Div(
                                id="predictions-table",
                                className="load-area",
                                style={"maxHeight": "calc(100vh - 375px)", "minHeight": "320px", "overflow": "auto"}
                            ),
                            page_buttons("predictions-pages"),
                        ], className="py-1")
                    ])
                ], width=12)
            ]),

            # Note: Shared stores are now in main app.py layout
        ], fluid=True),

        # Toast notifications OUTSIDE container
        dbc.Toast(
            id="refresh-toast",
            header="Performance Update",
            is_open=False,
            dismissable=True,
            icon="info",
            duration=3000,
            style={
                "position": "fixed",
                "top": 66,
                "right": 10,
                "width": 350,
                "zIndex": 9999
            }
        )
    ])
