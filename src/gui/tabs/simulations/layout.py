"""Simulations tab: layout."""

from datetime import datetime, timedelta

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.tabs import backtest, portfolio_simulation
from src.gui.utils.icons import icon_text
from src.gui.utils.key_figures import key_figure_row
from src.gui.utils.options import HORIZON_FILTER_OPTIONS


def create_layout():
    """The simulations of the live predictions, and the backtest on past news."""
    return dbc.Tabs([
        dbc.Tab(_create_trading_layout(), label="Trading", tab_id="sim-tab-trading",
                tab_class_name="nav-icon icon-flask-conical"),
        dbc.Tab(dbc.Container(backtest.create_layout(), fluid=True), label="Backtest",
                tab_id=backtest.SUBTAB_ID, tab_class_name="nav-icon icon-history"),
    ], id="sim-subtabs", active_tab="sim-tab-trading", className="mb-3")


def _create_trading_layout():
    return html.Div([
        dcc.Store(id="sim-action-result"),
        dcc.Store(id="sim-filter-sync-store", data={"entities": None, "horizon": None}),

        # Note: Shared stores are now in main app.py layout

        dbc.Container([
            portfolio_simulation.create_card(),
            # Portfolio settings and new simulations (native <details>: instant, no JS)
            dbc.Row([
                dbc.Col([
                    dbc.Card([
                        html.Details(
                            [
                                html.Summary(
                                    icon_text("briefcase", "Portfolio Settings"),
                                    className="create-sim-summary"
                                ),
                                dbc.CardBody([
                                    dbc.Row([
                                        dbc.Col([
                                            html.Label("Portfolio Capital", htmlFor="portfolio-capital-input", className="field-label"),
                                            dcc.Input(
                                                id="portfolio-capital-input",
                                                type="number",
                                                value=100000,
                                                min=0,
                                                step="any",
                                                persistence=True,
                                                persistence_type="local",
                                                className="form-control form-control-sm"
                                            ),
                                            portfolio_simulation.create_capital_switch(),
                                        ], width=6, md=3),
                                        dbc.Col([
                                            html.Label("Currency", htmlFor="portfolio-currency-dropdown", className="field-label"),
                                            dcc.Dropdown(
                                                id="portfolio-currency-dropdown",
                                                options=[
                                                    {"label": "USD ($)", "value": "USD"},
                                                    {"label": "EUR (\u20AC)", "value": "EUR"},
                                                    {"label": "GBP (\u00A3)", "value": "GBP"},
                                                ],
                                                value="USD",
                                                clearable=False,
                                                persistence=True,
                                                persistence_type="local",

                                            )
                                        ], width=6, md=2),
                                        dbc.Col([
                                            html.Label("Risk Adjustment", htmlFor="portfolio-risk-adjustment", className="field-label"),
                                            dcc.Dropdown(
                                                id="portfolio-risk-adjustment",
                                                options=[
                                                    {"label": "Conservative (50%)", "value": 0.5},
                                                    {"label": "Moderate (30%)", "value": 0.3},
                                                    {"label": "Aggressive (10%)", "value": 0.1},
                                                    {"label": "None (0%)", "value": 0.0},
                                                ],
                                                value=0.3,
                                                clearable=False,
                                                persistence=True,
                                                persistence_type="local",

                                            )
                                        ], width=12, md=3),
                                        dbc.Col([
                                            html.Div(id="portfolio-summary-display", className="mt-2")
                                        ], width=12, md=4)
                                    ], className="g-3")
                                ], className="py-2")
                            ],
                            className="create-sim-details",
                            open=False
                        ),
                        html.Details(
                            [
                                html.Summary(
                                    icon_text("plus", "Create New Simulations"),
                                    className="create-sim-summary"
                                ),
                                dbc.CardBody([
                                    dbc.Row([
                                        dbc.Col([
                                            html.Label("Entities", htmlFor="create-sim-entity-filter", className="field-label"),
                                            dcc.Dropdown(
                                                id="create-sim-entity-filter",
                                                multi=True,
                                                placeholder="All entities...",
                                                persistence=True,
                                                persistence_type="local",

                                            )
                                        ], width=12, md=6, className="mb-2 mb-md-0"),
                                        dbc.Col([
                                            html.Small("Selection Mode", className="field-label"),
                                            dcc.RadioItems(
                                                id="create-sim-mode",
                                                options=[
                                                    {"label": "Date Range", "value": "date_range"},
                                                    {"label": "Last N", "value": "last_n"}
                                                ],
                                                value="last_n",
                                                persistence=True,
                                                persistence_type="local",
                                                inline=True,

                                            )
                                        ], width=12, md=6)
                                    ], className="g-3 mb-2"),
                                    html.Div([
                                        dbc.Row([
                                            dbc.Col([
                                                html.Label("Date Range", htmlFor="create-sim-date-range", className="field-label"),
                                                dcc.DatePickerRange(
                                                    id="create-sim-date-range",
                                                    start_date=None,
                                                    end_date=None,
                                                    persistence=True,
                                                    persistence_type="local",
                                                                    )
                                            ], width=12)
                                        ], className="g-3")
                                    ], id="create-sim-date-range-container", className="mb-2"),
                                    dbc.Row([
                                        dbc.Col([
                                            html.Label("Horizon", htmlFor="create-sim-horizon-filter", className="field-label"),
                                            dcc.Dropdown(
                                                id="create-sim-horizon-filter",
                                                options=HORIZON_FILTER_OPTIONS,
                                                value="all",
                                                clearable=False,
                                                persistence=True,
                                                persistence_type="local",

                                            )
                                        ], width=6, md=2),
                                        dbc.Col([
                                            html.Label("Limit", htmlFor="create-sim-limit", className="field-label"),
                                            dcc.Input(
                                                id="create-sim-limit",
                                                type="number",
                                                value=50,
                                                min=1,
                                                max=500,
                                                persistence=True,
                                                persistence_type="local",
                                                className="form-control form-control-sm"
                                            )
                                        ], width=4, md=2),
                                        dbc.Col([
                                            html.Small("\u00a0", className="field-label"),
                                            dbc.Button(
                                                "Create",
                                                id="btn-create-simulations",
                                                color="primary",
                                                className="w-100",
                                                size="sm"
                                            )
                                        ], width=12, md=2, className="mt-2 mt-md-0 align-self-end")
                                    ], className="g-3"),
                                    html.Div(id="create-sim-status", className="mt-2")
                                ], className="py-3")
                            ],
                            className="create-sim-details",
                            open=False
                        )
                    ])
                ], width=12)
            ], className="mb-3"),

            key_figure_row("simulations-figures"),

            # Filters and table
            dbc.Row([
                dbc.Col([
                    dbc.Card([
                        dbc.CardHeader([
                            html.H5(icon_text("flask-conical", "Trading Simulations")),
                            html.Div([
                                dbc.Button(
                                    icon_text("refresh-cw", "Resimulate All"),
                                    id="btn-resimulate-all-simulations",
                                    color="primary", outline=True,
                                    size="sm",
                                    title="Recalculate all existing simulations with latest market data"
                                ),
                                dbc.Button(
                                    icon_text("trash-2", "Clear All"),
                                    id="btn-clear-all-simulations",
                                    color="danger", outline=True,
                                    size="sm",
                                    title="Delete all simulations from database"
                                ),
                            ], className="card-tools"),
                        ]),
                        dbc.CardBody([
                            dbc.Row([
                                dbc.Col([
                                    html.Label("Entity/Ticker", htmlFor="sim-entity-filter", className="field-label"),
                                    dcc.Dropdown(
                                        id="sim-entity-filter",
                                        multi=True,
                                        placeholder="All entities...",
                                        persistence=True,
                                        persistence_type="local",

                                    )
                                ], width=12, md=4),
                                dbc.Col([
                                    html.Label("Date Range", htmlFor="sim-date-filter", className="field-label"),
                                    dcc.DatePickerRange(
                                        id="sim-date-filter",
                                        start_date=(datetime.now() - timedelta(days=7)).date(),
                                        end_date=datetime.now().date(),
                                        persistence=True,
                                        persistence_type="local",
                                            )
                                ], width=3),
                                dbc.Col([
                                    html.Label("Horizon", htmlFor="sim-horizon-filter", className="field-label"),
                                    dcc.Dropdown(
                                        id="sim-horizon-filter",
                                        options=HORIZON_FILTER_OPTIONS,
                                        value="all",
                                        clearable=False,
                                        persistence=True,
                                        persistence_type="local",

                                    )
                                ], width=2),
                                dbc.Col([
                                    html.Label("Decision", htmlFor="sim-decision-filter", className="field-label"),
                                    dcc.Dropdown(
                                        id="sim-decision-filter",
                                        options=[
                                            {"label": "All", "value": "all"},
                                            {"label": "Buy", "value": "buy"},
                                            {"label": "Sell", "value": "sell"},
                                            {"label": "Hold", "value": "hold"},
                                        ],
                                        value="all",
                                        clearable=False,
                                        persistence=True,
                                        persistence_type="local",

                                    )
                                ], width=3)
                            ])
                        ], className="filter-bar"),
                        dbc.CardBody([
                            html.Div(
                                id="simulation-table",
                                className="load-area",
                                style={"maxHeight": "calc(100vh - 280px)", "minHeight": "320px", "overflow": "auto"}
                            )
                        ], className="py-1")
                    ])
                ], width=12)
            ]),

            # Status alerts
            html.Div(id="resimulate-status"),

            # Clear All Simulations Confirmation Modal
            dbc.Modal([
                dbc.ModalHeader(dbc.ModalTitle(icon_text("triangle-alert", "Confirm Delete All Simulations"))),
                dbc.ModalBody([
                    html.P("Are you sure you want to delete ALL simulations? This action cannot be undone."),
                    html.P(html.Strong("This will permanently remove all simulation data from the database."), className="text-danger")
                ]),
                dbc.ModalFooter([
                    dbc.Button("Cancel", id="btn-cancel-clear-simulations", color="secondary", className="me-2"),
                    dbc.Button("Delete All", id="btn-confirm-clear-simulations", color="danger")
                ])
            ], id="modal-clear-all-simulations", is_open=False),

            # Resimulate All Confirmation Modal
            dbc.Modal([
                dbc.ModalHeader(dbc.ModalTitle(icon_text("refresh-cw", "Confirm Resimulate All"))),
                dbc.ModalBody([
                    html.P("This will recalculate all existing simulations with the latest market data."),
                    html.P("Depending on the number of simulations, this may take a few moments."),
                    html.P(html.Strong("All simulation results will be updated with fresh data."), className="text-info")
                ]),
                dbc.ModalFooter([
                    dbc.Button("Cancel", id="btn-cancel-resimulate-simulations", color="secondary", className="me-2"),
                    dbc.Button("Resimulate All", id="btn-confirm-resimulate-simulations", color="primary")
                ])
            ], id="modal-resimulate-all-simulations", is_open=False)
        ], fluid=True),

        # Toast for refresh feedback (simulations-specific)
        html.Div(id="simulations-toast-area"),
    ])
