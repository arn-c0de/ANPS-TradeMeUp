"""
Statistics Tab - Layout Definition
"""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.utils.date_filter import date_range_picker
from src.gui.utils.form_fields import labeled_field
from src.gui.utils.icons import icon_text
from src.gui.utils.plot_theme import OVERVIEW_CONFIG, loading_figure


def _full_row(content, class_name: str | None = "mb-3") -> dbc.Row:
    """Row with one element over the whole width."""
    return dbc.Row([dbc.Col([content], width=12)], **({"className": class_name} if class_name else {}))


def _card(icon_name: str, title: str, content, **body) -> dbc.Card:
    return dbc.Card(className="h-100", children=[
        dbc.CardHeader(html.H5(icon_text(icon_name, title))),
        dbc.CardBody([content], **body),
    ])


def _graph(graph_id: str, **props) -> dcc.Graph:
    return dcc.Graph(id=graph_id, figure=loading_figure(), config=OVERVIEW_CONFIG, **props)


def _chart_card(icon_name: str, title: str, graph_id: str, **body) -> dbc.Card:
    return _card(icon_name, title, _graph(graph_id, style={"height": "240px"}), **body)


def _card_with_control(icon_name: str, title: str, control, content) -> dbc.Card:
    """Card with a search field or selection in its header."""
    return dbc.Card([
        dbc.CardHeader([
            html.Div([html.H5(icon_text(icon_name, title), className="mb-0"), control],
                     className="d-flex align-items-center justify-content-between"),
        ]),
        dbc.CardBody(content if isinstance(content, list) else [content]),
    ])


def _entity_list_card(direction: str, icon_name: str, title: str) -> dbc.Col:
    """Searchable, infinitely scrolling entity list for one sentiment direction."""
    return dbc.Col([_card_with_control(icon_name, title, dbc.Input(
        id=f"{direction}-entity-search-input",
        type="text",
        placeholder="Search entities...",
        className="d-inline-block ms-3",
        style={"width": "200px"},
        debounce=True,
    ), [
        html.Div(
            id=f"top-{direction}-entities",
            className="load-area",
            style={"maxHeight": "300px", "overflowY": "auto", "overflowX": "hidden"},
        ),
        dcc.Input(id=f"{direction}-entities-scroll-trigger", type="hidden", value="0"),
        html.Small("Sorted by average sentiment, weighted by the number of articles",
                   className="text-muted d-block mt-2"),
    ])], lg=6)


def _details_modal(kind: str, modal_id: str) -> dbc.Modal:
    """Large dialog; a callback fills in title and body."""
    return dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle(id=f"{kind}-modal-title")),
        dbc.ModalBody(id=f"{kind}-modal-body"),
        dbc.ModalFooter([dbc.Button("Close", id=f"close-{kind}-modal", className="ms-auto")]),
    ], id=modal_id, size="xl", scrollable=True)


def _filter_card() -> dbc.Card:
    """Time period of the whole tab."""
    return dbc.Card([
        dbc.CardBody([
            dbc.Row([
                labeled_field("Granularity", dcc.Dropdown(
                    id="stats-granularity",
                    options=[
                        {"label": "Minutes", "value": "minutes"},
                        {"label": "Days", "value": "days"},
                        {"label": "Weeks", "value": "weeks"},
                        {"label": "Months", "value": "months"},
                        {"label": "Years", "value": "years"},
                        {"label": "All Time", "value": "all"},
                    ],
                    value="all",
                    clearable=False,
                ), width=2),
                labeled_field("Date Range", date_range_picker("stats-date-range"), width=3),
                dbc.Col([
                    html.Small("Quick Select", className="field-label"),
                    dbc.ButtonGroup([
                        dbc.Button(period.capitalize() if period == "all" else period, id=f"quick-{period}",
                                   size="sm", outline=period != "all", color="primary")
                        for period in ("1h", "12h", "24h", "7d", "30d", "90d", "1y", "all")
                    ], size="sm"),
                ], width=4),
                labeled_field("Custom (h)", dbc.Input(
                    id="custom-hours-input", type="number", placeholder="e.g. 6", min=1, max=8760,
                    debounce=True, size="sm",
                ), width=2),
                dbc.Col([
                    html.Small("\u00a0", className="field-label"),
                    dbc.Button("Reset", id="stats-reset-filter", size="sm", color="secondary", outline=True,
                               className="w-100"),
                ], width=1),
            ], className="g-2"),
        ], className="filter-bar"),
    ])


def _sentiment_card() -> dbc.Card:
    return _card_with_control("chart-column", "Entity Sentiment Analysis", dbc.Select(
        id="sentiment-timeframe-selector",
        options=[
            {"label": "Last 7 Days", "value": "7d"},
            {"label": "Last 30 Days", "value": "30d"},
            {"label": "Last 90 Days", "value": "90d"},
            {"label": "All Time", "value": "all"},
        ],
        value="30d",
        className="w-auto d-inline-block ms-3",
        style={"width": "150px"},
    ), _graph("entity-sentiment-chart"))


def _entity_details_card() -> dbc.Card:
    return _card_with_control("building-2", "Entity Details", dbc.Input(
        id="entity-search-input",
        type="text",
        placeholder="Search entities...",
        className="d-inline-block ms-3",
        style={"width": "min(300px, 45vw)"},
    ), html.Div(
        id="entity-details-table",
        className="load-area",
        style={"maxHeight": "500px", "overflowY": "auto", "overflowX": "auto"},
    ))


def create_layout() -> dbc.Container:
    """Create statistics tab layout"""
    clipped = {"style": {"overflow": "hidden"}}
    return dbc.Container([
        _full_row(_filter_card()),
        _full_row(html.Div(id="statistics-metrics", className="load-area")),
        dbc.Row([
            dbc.Col([_chart_card("trending-up", "Event Type Distribution", "event-distribution-chart")], lg=6),
            dbc.Col([_chart_card("target", "Quality Distribution", "quality-distribution-chart")], lg=6),
        ], className="row-gap-3 mb-3"),
        dbc.Row([
            dbc.Col([_chart_card("smile", "Sentiment Distribution", "sentiment-distribution-chart", **clipped)], lg=4),
            dbc.Col([_chart_card("zap", "Impact Score Distribution", "impact-distribution-chart", **clipped)], lg=4),
            dbc.Col([_card("building-2", "Top Entities",
                           html.Div(id="top-entities-list", className="load-area scroll-240"))], lg=4),
        ], className="row-gap-3 mb-3"),
        _full_row(_card("trending-up", "Market Index Trends & Tracked Stocks",
                        html.Div(id="index-trends-display", className="load-area"))),
        _full_row(_sentiment_card()),
        dbc.Row([
            _entity_list_card("positive", "trending-up", "Positive Entities"),
            _entity_list_card("negative", "trending-down", "Negative Entities"),
        ], className="g-3 mb-3"),
        _full_row(_entity_details_card()),
        _full_row(_chart_card("newspaper", "News Volume Over Time", "news-volume-chart"), class_name=None),

        _details_modal("entity", "entity-details-modal"),
        _details_modal("stock", "stock-predictions-modal"),

        # Toast notification for missing predictions
        dbc.Toast(
            "No prediction found for this news article. The prediction may not have been created yet.",
            id="no-prediction-toast",
            header=icon_text("triangle-alert", "No Prediction Found"),
            is_open=False,
            dismissable=True,
            icon="warning",
            duration=4000,
            style={"position": "fixed", "top": 66, "right": 10, "width": 350, "zIndex": 9999},
        ),

        dcc.Store(id="selected-entity-store"),
        dcc.Store(id="active-filter-store", data="all"),
        dcc.Store(id="entity-table-sort-store", data={"column": None, "direction": None}),
        # Limits of the lists that grow while scrolling
        dcc.Store(id="positive-entities-limit"),
        dcc.Store(id="negative-entities-limit"),
    ], fluid=True)
