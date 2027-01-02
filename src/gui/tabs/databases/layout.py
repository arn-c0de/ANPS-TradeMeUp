"""Databases tab: layout."""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.access import MAX_IMPORT_BYTES
from src.gui.helpers.record_browser import delete_modal
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.options import EXPORT_TIMERANGE_OPTIONS

from .tables import _TABLE_ORDER_EXPORT


def create_layout() -> dbc.Container:
    return dbc.Container([
        dbc.Card([
            dbc.CardHeader([
                html.H5(icon_text("database", "Table Overview")),
                dbc.Button(icon_text("refresh-cw", "Refresh Stats"), id="db-refresh-stats",
                           color="secondary", outline=True, size="sm"),
            ]),
            # Populated by callback
            dbc.CardBody(html.Div(id="db-stats-row", className="load-area")),
        ], className="mb-3"),

        # Main sub-tabs
        dbc.Tabs([
            # ── Browse ────────────────────────────────────────────────────────
            dbc.Tab(label="Browse", tab_class_name="nav-icon icon-search", tab_id="db-tab-browse", children=[
                dbc.Card(className="mt-3", children=[
                    dbc.Tabs([
                        # News browser
                        dbc.Tab(label="News", tab_class_name="nav-icon icon-newspaper", tab_id="db-browse-news", children=[
                            dbc.CardBody(className="py-2", children=[
                                html.Div(id="db-news-table-container", className="load-area"),
                                html.Div(id="db-news-page-controls"),
                                # Delete modal trigger
                                html.Div(id="db-news-delete-status", className="mt-2"),
                            ])
                        ]),
                        # Predictions browser
                        dbc.Tab(label="Predictions", tab_class_name="nav-icon icon-target", tab_id="db-browse-preds", children=[
                            dbc.CardBody(className="py-2", children=[
                                html.Div(id="db-pred-table-container", className="load-area"),
                                html.Div(id="db-pred-page-controls"),
                                html.Div(id="db-pred-delete-status", className="mt-2"),
                            ])
                        ]),
                        # Simulations browser
                        dbc.Tab(label="Simulations", tab_class_name="nav-icon icon-flask-conical", tab_id="db-browse-sims", children=[
                            dbc.CardBody(className="py-2", children=[
                                html.Div(id="db-sim-table-container", className="load-area"),
                                html.Div(id="db-sim-page-controls"),
                                html.Div(id="db-sim-delete-status", className="mt-2"),
                            ])
                        ]),
                    ], id="db-browse-subtabs", active_tab="db-browse-news", className="card-tabs"),
                ])
            ]),

            # ── Export ────────────────────────────────────────────────────────
            dbc.Tab(label="Export", tab_class_name="nav-icon icon-upload", tab_id="db-tab-export", children=[
                html.Div(className="pt-3", children=[
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader(html.H6("Export Database to .tmu File", className="mb-0 fw-semibold")),
                                dbc.CardBody([
                                    html.P(
                                        "Select which tables to include in the export. "
                                        "The file will contain all records along with the local import/export history.",
                                        className="text-muted small mb-3"
                                    ),
                                    # Time window
                                    dbc.Label("Time Window", className="fw-semibold small"),
                                    dbc.Row([
                                        dbc.Col([
                                            dcc.Dropdown(
                                                id="db-export-timerange",
                                                options=EXPORT_TIMERANGE_OPTIONS,
                                                value="all",
                                                clearable=False,
                                                className="mb-2",
                                            )
                                        ], md=6),
                                        dbc.Col([
                                            html.Div(id="db-export-custom-dates-wrap", children=[
                                                dcc.DatePickerRange(
                                                    id="db-export-custom-dates",
                                                    display_format="YYYY-MM-DD",
                                                    start_date=None,
                                                    end_date=None,
                                                )
                                            ], style={"display": "none"}),
                                        ], md=6),
                                    ], className="mb-3"),
                                    html.Hr(className="my-3"),
                                    dbc.Label("Tables to export", className="fw-semibold small"),
                                    dcc.Checklist(
                                        id="db-export-tables",
                                        options=[{"label": f" {t}", "value": t} for t in _TABLE_ORDER_EXPORT],
                                        value=_TABLE_ORDER_EXPORT,
                                        className="check-columns mb-3 small",
                                    ),
                                    dbc.Row([
                                        dbc.Col(
                                            dbc.Button("Select All", id="db-export-select-all",
                                                       size="sm", color="secondary", outline=True),
                                            width="auto"
                                        ),
                                        dbc.Col(
                                            dbc.Button("Clear All", id="db-export-clear-all",
                                                       size="sm", color="secondary", outline=True),
                                            width="auto"
                                        ),
                                    ], className="mb-4"),
                                    dbc.Alert(
                                        "The export embeds the full local history so any system that imports "
                                        "this file will see when and where it was originally created.",
                                        color="info", className="small mb-4"
                                    ),
                                    dbc.Button(icon_text("download", "Export to .tmu"), id="db-export-btn",
                                               color="primary"),
                                    html.Div(id="db-export-status", className="mt-3"),
                                    dcc.Download(id="db-export-download"),
                                ])
                            ], className="mb-3")
                        ], md=8)
                    ])
                ])
            ]),

            # ── Import ────────────────────────────────────────────────────────
            dbc.Tab(label="Import", tab_class_name="nav-icon icon-download", tab_id="db-tab-import", children=[
                html.Div(className="pt-3", children=[
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader(html.H6("Import from .tmu File", className="mb-0 fw-semibold")),
                                dbc.CardBody([
                                    dcc.Upload(
                                        id="db-import-upload",
                                        children=html.Div([
                                            icon("upload", "me-2"),
                                            html.Span("Drag & drop a .tmu file here, or "),
                                            html.A("click to browse", className="text-primary"),
                                        ]),
                                        accept=".tmu,.json",
                                        max_size=MAX_IMPORT_BYTES,
                                        className="upload-zone mb-3",
                                    ),
                                    # Preview area
                                    html.Div(id="db-import-preview"),
                                    # Mode selector
                                    html.Div(id="db-import-mode-section", style={"display": "none"}, children=[
                                        html.Hr(),
                                        dbc.Label("Time Filter (optional)", className="fw-semibold small"),
                                        html.P("Only import records within this date range. Leave as 'All data' to import everything.",
                                               className="text-muted small mb-2"),
                                        dbc.Row([
                                            dbc.Col([
                                                dcc.Dropdown(
                                                    id="db-import-timerange",
                                                    options=EXPORT_TIMERANGE_OPTIONS,
                                                    value="all",
                                                    clearable=False,
                                                    className="mb-2",
                                                )
                                            ], md=6),
                                            dbc.Col([
                                                html.Div(id="db-import-custom-dates-wrap", children=[
                                                    dcc.DatePickerRange(
                                                        id="db-import-custom-dates",
                                                        display_format="YYYY-MM-DD",
                                                    )
                                                ], style={"display": "none"}),
                                            ], md=6),
                                        ], className="mb-3"),
                                        html.Hr(),
                                        dbc.Label("Import Mode", className="fw-semibold small"),
                                        dbc.RadioItems(
                                            id="db-import-mode",
                                            options=[
                                                {"label": " Merge — add new records, skip duplicates (safe)",
                                                 "value": "merge"},
                                                {"label": " Replace — clear selected tables first, then insert all records (destructive!)",
                                                 "value": "replace"},
                                            ],
                                            value="merge",
                                            className="mb-3 small",
                                        ),
                                        dbc.Alert(
                                            "Replace mode requires the full date range. A successful import permanently "
                                            "replaces existing records in the imported tables.",
                                            id="db-import-replace-warning",
                                            color="warning",
                                            style={"display": "none"},
                                            className="small mb-3",
                                        ),
                                        dbc.Button(icon_text("check", "Confirm Import"), id="db-import-confirm-btn",
                                                   color="success"),
                                        html.Div(id="db-import-result", className="mt-3"),
                                    ]),
                                ])
                            ], className="mb-3")
                        ], md=8)
                    ])
                ])
            ]),

            # ── History ───────────────────────────────────────────────────────
            dbc.Tab(label="History", tab_class_name="nav-icon icon-history", tab_id="db-tab-history", children=[
                html.Div(className="pt-3", children=[
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader([
                                    dbc.Row([
                                        dbc.Col(html.H6("Import / Export History", className="mb-0 fw-semibold")),
                                        dbc.Col(
                                            dbc.Button(icon_text("refresh-cw", "Refresh"), id="db-history-refresh",
                                                       size="sm", color="secondary", outline=True),
                                            width="auto"
                                        ),
                                        dbc.Col(
                                            dcc.ConfirmDialogProvider(
                                                dbc.Button(icon_text("trash-2", "Clear History"), size="sm",
                                                           color="danger", outline=True),
                                                id="db-history-clear-btn",
                                                message="Delete the history of imports and exports? This cannot be undone."),
                                            width="auto"
                                        ),
                                    ], align="center")
                                ]),
                                dbc.CardBody([
                                    html.Div(id="db-history-table"),
                                    html.Div(id="db-history-clear-status", className="mt-2"),
                                ])
                            ], className="mb-3")
                        ], width=12)
                    ])
                ])
            ]),
        ], id="db-main-tabs", active_tab="db-tab-browse"),

        # Shared state
        dcc.Store(id="db-news-page", data=0),
        dcc.Store(id="db-pred-page", data=0),
        dcc.Store(id="db-sim-page", data=0),
        dcc.Store(id="db-import-parsed", data=None),
        dcc.Store(id="db-delete-news-id", data=None),
        dcc.Store(id="db-delete-pred-id", data=None),
        dcc.Store(id="db-delete-sim-id", data=None),

        # Delete confirmation modals
        delete_modal("news", "Delete News Article", [
            html.Hr(),
            dbc.Switch(
                id="db-news-delete-also-preds",
                label="Also delete all predictions linked to this article",
                value=True,
                className="mt-2"
            ),
        ]),
        delete_modal("pred", "Delete Prediction", [
            html.P("This will also remove any associated outcomes and simulations.",
                   className="text-warning small mt-2"),
        ]),
        delete_modal("sim", "Delete Simulation"),

    ], fluid=True)
