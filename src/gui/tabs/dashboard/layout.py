"""Dashboard tab: layout."""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.tabs import dashboard_overview
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.plot_theme import OVERVIEW_CONFIG, loading_figure
from src.utils.log_retention import LOG_RETENTION_HOURS

from .logs import _build_log_viewer


def create_layout():
    """Create dashboard tab layout"""
    return html.Div([
        # Note: Shared stores are now in main app.py layout

        dbc.Container([
        # Only filled while the news or the markets are alarming
        html.Div(id="dashboard-day-trades"),
        html.Div(id="dashboard-crisis"),
        html.Div(id="dashboard-metrics", className="load-area"),

        # What the other tabs know, each card with a link to its tab
        dashboard_overview.create_overview(),

        # Market: what came in and what it means
        dbc.Row([
            dbc.Col(
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("newspaper", "Recent News"))),
                    dbc.CardBody(
                        html.Div(id="recent-news-table", className="load-area"),
                        className="py-1",
                    ),
                ], className="h-100"),
                id="recent-news-card", lg=8,
            ),
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("thermometer", "Market Regime"))),
                    dbc.CardBody(html.Div(id="market-regime-display", className="load-area"), className="py-2"),
                ], id="market-regime-card", className="mb-3"),
                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("trophy", "Top Performers")),
                        dcc.Dropdown(
                            id="top-performers-timeframe",
                            options=[
                                {'label': '1h', 'value': '1h'},
                                {'label': '12h', 'value': '12h'},
                                {'label': '24h', 'value': '24h'},
                                {'label': '5d', 'value': '5d'},
                                {'label': '30d', 'value': '30d'},
                                {'label': '1y', 'value': '1y'},
                                {'label': 'All', 'value': 'all'}
                            ],
                            value='24h',
                            clearable=False,
                            style={"width": "84px", "flex": "none"}
                        )
                    ]),
                    dbc.CardBody(html.Div(id="top-performers-list", className="load-area fill-scroll"),
                                 className="py-1"),
                ], id="top-performers-card"),
            ], lg=4, className="fill-col"),
        ], className="row-gap-3 mb-3 fill-row"),

        # Results: how good the predictions were, and what comes next
        dbc.Row([
            dbc.Col(
                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("chart-line", "Model Accuracy")),
                        html.Span("Last 30 days", className="text-muted small"),
                    ]),
                    dbc.CardBody([
                        html.Div(id="horizon-accuracy", className="load-area mb-2"),
                        dcc.Graph(id="performance-chart", figure=loading_figure(), config=OVERVIEW_CONFIG,
                                  responsive=True, style={"flex": "1 1 220px", "minHeight": "220px"}),
                    ], className="py-2 d-flex flex-column"),
                ], className="h-100"),
                id="accuracy-card", lg=8,
            ),
            dbc.Col(
                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("calendar", "Coming Up")),
                        html.A(["Calendar", icon("arrow-right", "ms-1")], href="#calendar", className="card-link small"),
                    ]),
                    dbc.CardBody(html.Div(id="overview-calendar", className="load-area"), className="py-2"),
                ], className="h-100"),
                id="calendar-card", lg=4,
            ),
        ], className="row-gap-3 mb-3 fill-row"),

        # Operations: what the agents do, and the log behind it
        dbc.Row([
            dbc.Col(
                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("scroll-text", "Server Logs")),
                        html.Div([
                            html.Span(f"Last {LOG_RETENTION_HOURS}h, pauses while scrolled up",
                                      className="text-muted small"),
                            dbc.Switch(id="server-logs-live-toggle", label="Live", value=True, className="mb-0"),
                            dbc.Button(icon("maximize"), id="open-server-logs-modal", color="secondary",
                                       outline=True, size="sm", title="Fullscreen"),
                        ], className="card-tools"),
                    ]),
                    dbc.CardBody([
                        html.Div(
                            id="server-logs-scroll-container",
                            className="log-view",
                            style={"height": "320px", "overflowY": "auto"},
                            children=_build_log_viewer("server-logs-display", "server-logs-end-marker"),
                        ),
                        html.Div(id="server-logs-scroll-trigger", style={"display": "none"}),
                    ]),
                ], className="h-100"),
                id="server-logs-card", lg=8,
            ),
            dbc.Col(
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("activity", "Agent Activity"))),
                    dbc.CardBody(
                        html.Div(id="live-agent-activity", className="load-area",
                                 style={"maxHeight": "320px", "overflowY": "auto"}),
                        className="py-2",
                    ),
                ], className="h-100"),
                id="agent-activity-card", lg=4,
            ),
        ], className="row-gap-3 mb-3 fill-row"),
        dbc.Modal(
            [
                dbc.ModalHeader(
                    dbc.ModalTitle(icon_text("scroll-text", "Server Logs Fullscreen")),
                    close_button=False,
                ),
                dbc.ModalBody(
                    [
                        html.Small(
                            "Live view only follows new entries while you stay at the bottom.",
                            className="text-muted d-block mb-2",
                        ),
                        html.Div(
                            id="server-logs-modal-scroll-container",
                            className="log-view",
                            style={"height": "68vh", "overflowY": "auto"},
                            children=_build_log_viewer("server-logs-modal-display", "server-logs-modal-end-marker"),
                        ),
                    ]
                ),
                dbc.ModalFooter(
                    dbc.Button("Close", id="close-server-logs-modal", color="secondary")
                ),
            ],
            id="server-logs-modal",
            is_open=False,
            size="xl",
            scrollable=False,
            centered=True,
        )
        ], fluid=True)
    ])
