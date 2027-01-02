"""
Statistics Tab - Layout Definition
"""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.utils.icons import icon_text
from src.gui.utils.plot_theme import OVERVIEW_CONFIG, loading_figure


def _entity_list_card(direction: str, icon_name: str, title: str) -> dbc.Col:
    """Searchable, infinitely scrolling entity list for one sentiment direction."""
    return dbc.Col([
        dbc.Card([
            dbc.CardHeader([
                html.Div([
                    html.H5(icon_text(icon_name, title), className="mb-0"),
                    dbc.Input(
                        id=f"{direction}-entity-search-input",
                        type="text",
                        placeholder="Search entities...",
                        className="d-inline-block ms-3",
                        style={"width": "200px"},
                        debounce=True
                    )
                ], className="d-flex align-items-center justify-content-between")
            ]),
            dbc.CardBody([
                html.Div(
                    id=f"top-{direction}-entities",
                    className="load-area",
                    style={"maxHeight": "300px", "overflowY": "auto", "overflowX": "hidden"}
                ),
                dcc.Input(id=f"{direction}-entities-scroll-trigger", type="hidden", value="0"),
                html.Small("Sorted by average sentiment, weighted by the number of articles", className="text-muted d-block mt-2")
            ])
        ])
    ], lg=6)


def create_layout():
    """Create statistics tab layout"""
    return dbc.Container([
        # Time Period Filter (compact control section)
        dbc.Row([
            dbc.Col([
                dbc.Card([
                    dbc.CardBody([
                        dbc.Row([
                            dbc.Col([
                                html.Label("Granularity", htmlFor="stats-granularity", className="field-label"),
                                dcc.Dropdown(
                                    id="stats-granularity",
                                    options=[
                                        {"label": "Minutes", "value": "minutes"},
                                        {"label": "Days", "value": "days"},
                                        {"label": "Weeks", "value": "weeks"},
                                        {"label": "Months", "value": "months"},
                                        {"label": "Years", "value": "years"},
                                        {"label": "All Time", "value": "all"}
                                    ],
                                    value="all",
                                    clearable=False
                                )
                            ], width=2),
                            dbc.Col([
                                html.Label("Date Range", htmlFor="stats-date-range", className="field-label"),
                                dcc.DatePickerRange(
                                    id="stats-date-range",
                                    start_date=None,
                                    end_date=None,
                                    display_format="YYYY-MM-DD"
                                )
                            ], width=3),
                            dbc.Col([
                                html.Small("Quick Select", className="field-label"),
                                dbc.ButtonGroup([
                                    dbc.Button("1h", id="quick-1h", size="sm", outline=True, color="primary"),
                                    dbc.Button("12h", id="quick-12h", size="sm", outline=True, color="primary"),
                                    dbc.Button("24h", id="quick-24h", size="sm", outline=True, color="primary"),
                                    dbc.Button("7d", id="quick-7d", size="sm", outline=True, color="primary"),
                                    dbc.Button("30d", id="quick-30d", size="sm", outline=True, color="primary"),
                                    dbc.Button("90d", id="quick-90d", size="sm", outline=True, color="primary"),
                                    dbc.Button("1y", id="quick-1y", size="sm", outline=True, color="primary"),
                                    dbc.Button("All", id="quick-all", size="sm", outline=False, color="primary")
                                ], size="sm")
                            ], width=4),
                            dbc.Col([
                                html.Label("Custom (h)", htmlFor="custom-hours-input", className="field-label"),
                                dbc.Input(
                                    id="custom-hours-input",
                                    type="number",
                                    placeholder="e.g. 6",
                                    min=1,
                                    max=8760,
                                    debounce=True,
                                    size="sm"
                                )
                            ], width=2),
                            dbc.Col([
                                html.Small("\u00a0", className="field-label"),
                                dbc.Button(
                                    "Reset",
                                    id="stats-reset-filter",
                                    size="sm",
                                    color="secondary",
                                    outline=True,
                                    className="w-100"
                                )
                            ], width=1)
                        ], className="g-2")
                    ], className="filter-bar")
                ])
            ], width=12)
        ], className="mb-3"),

        # Overall Metrics (compact top bar)
        dbc.Row([
            dbc.Col([
                html.Div(id="statistics-metrics", className="load-area")
            ], width=12)
        ], className="mb-3"),

        # Event & Quality Distribution
        dbc.Row([
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("trending-up", "Event Type Distribution"))),
                    dbc.CardBody([
                        dcc.Graph(id="event-distribution-chart", figure=loading_figure(), config=OVERVIEW_CONFIG, style={"height": "240px"})
                    ])
                ])
            ], lg=6),
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("target", "Quality Distribution"))),
                    dbc.CardBody([
                        dcc.Graph(id="quality-distribution-chart", figure=loading_figure(), config=OVERVIEW_CONFIG, style={"height": "240px"})
                    ])
                ])
            ], lg=6)
        ], className="row-gap-3 mb-3"),

        # Sentiment, Impact & Top Entities
        dbc.Row([
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("smile", "Sentiment Distribution"))),
                    dbc.CardBody([
                        dcc.Graph(id="sentiment-distribution-chart", figure=loading_figure(), config=OVERVIEW_CONFIG, style={"height": "240px"})
                    ], style={"overflow": "hidden"})
                ])
            ], lg=4),
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("zap", "Impact Score Distribution"))),
                    dbc.CardBody([
                        dcc.Graph(id="impact-distribution-chart", figure=loading_figure(), config=OVERVIEW_CONFIG, style={"height": "240px"})
                    ], style={"overflow": "hidden"})
                ])
            ], lg=4),
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("building-2", "Top Entities"))),
                    dbc.CardBody([
                        html.Div(id="top-entities-list", className="load-area scroll-240")
                    ])
                ])
            ], lg=4)
        ], className="row-gap-3 mb-3"),

        # Index Trends & Stock Performance
        dbc.Row([
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("trending-up", "Market Index Trends & Tracked Stocks"))),
                    dbc.CardBody([
                        html.Div(id="index-trends-display", className="load-area")
                    ])
                ])
            ], width=12)
        ], className="mb-3"),

        # Entity Sentiment Analysis
        dbc.Row([
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader([
                        html.Div([
                            html.H5(icon_text("chart-column", "Entity Sentiment Analysis"), className="mb-0"),
                            dbc.Select(
                                id="sentiment-timeframe-selector",
                                options=[
                                    {"label": "Last 7 Days", "value": "7d"},
                                    {"label": "Last 30 Days", "value": "30d"},
                                    {"label": "Last 90 Days", "value": "90d"},
                                    {"label": "All Time", "value": "all"}
                                ],
                                value="30d",
                                className="w-auto d-inline-block ms-3",
                                style={"width": "150px"}
                            )
                        ], className="d-flex align-items-center justify-content-between")
                    ]),
                    dbc.CardBody([
                        dcc.Graph(id="entity-sentiment-chart", figure=loading_figure(), config=OVERVIEW_CONFIG)
                    ])
                ])
            ], width=12)
        ], className="mb-3"),

        # Top Positive & Negative Entities
        dbc.Row([
            _entity_list_card("positive", "trending-up", "Positive Entities"),
            _entity_list_card("negative", "trending-down", "Negative Entities"),
        ], className="g-3 mb-3"),

        # Entity Details Table
        dbc.Row([
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader([
                        html.Div([
                            html.H5(icon_text("building-2", "Entity Details"), className="mb-0"),
                            dbc.Input(
                                id="entity-search-input",
                                type="text",
                                placeholder="Search entities...",
                                className="d-inline-block ms-3",
                                style={"width": "min(300px, 45vw)"}
                            )
                        ], className="d-flex align-items-center justify-content-between")
                    ]),
                    dbc.CardBody([
                        html.Div(
                            id="entity-details-table",
                            className="load-area",
                            style={
                                "maxHeight": "500px",
                                "overflowY": "auto",
                                "overflowX": "auto"
                            }
                        )
                    ])
                ])
            ], width=12)
        ], className="mb-3"),

        # News Volume Over Time
        dbc.Row([
            dbc.Col([
                dbc.Card(className="h-100", children=[
                    dbc.CardHeader(html.H5(icon_text("newspaper", "News Volume Over Time"))),
                    dbc.CardBody([
                        dcc.Graph(id="news-volume-chart", figure=loading_figure(), config=OVERVIEW_CONFIG, style={"height": "240px"})
                    ])
                ])
            ], width=12)
        ]),

        # Entity Details Modal
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle(id="entity-modal-title")),
            dbc.ModalBody(id="entity-modal-body"),
            dbc.ModalFooter([
                dbc.Button("Close", id="close-entity-modal", className="ms-auto")
            ])
        ], id="entity-details-modal", size="xl", scrollable=True),

        # Stock Predictions Modal
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle(id="stock-modal-title")),
            dbc.ModalBody(id="stock-modal-body"),
            dbc.ModalFooter([
                dbc.Button("Close", id="close-stock-modal", className="ms-auto")
            ])
        ], id="stock-predictions-modal", size="xl", scrollable=True),

        # Toast notification for missing predictions
        dbc.Toast(
            "No prediction found for this news article. The prediction may not have been created yet.",
            id="no-prediction-toast",
            header=icon_text("triangle-alert", "No Prediction Found"),
            is_open=False,
            dismissable=True,
            icon="warning",
            duration=4000,
            style={
                "position": "fixed",
                "top": 66,
                "right": 10,
                "width": 350,
                "zIndex": 9999
            }
        ),

        # Store for selected entity
        dcc.Store(id="selected-entity-store"),

        # Store for active time filter
        dcc.Store(id="active-filter-store", data="all"),

        # Store for table sorting state
        dcc.Store(id="entity-table-sort-store", data={"column": None, "direction": None}),

        # Stores for infinite scroll limits
        dcc.Store(id="positive-entities-limit"),
        dcc.Store(id="negative-entities-limit")
    ], fluid=True)
