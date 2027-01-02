"""Databases tab: layout."""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.access import MAX_IMPORT_BYTES
from src.gui.helpers.record_browser import delete_modal
from src.gui.utils.date_filter import date_range_picker
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.options import EXPORT_TIMERANGE_OPTIONS

from .tables import _TABLE_ORDER_EXPORT


def _tab(label: str, icon_name: str, tab_id: str, content) -> dbc.Tab:
    return dbc.Tab(label=label, tab_class_name=f"nav-icon icon-{icon_name}", tab_id=tab_id, children=[content])


def _browser(kind: str) -> dbc.CardBody:
    """Table of one kind of record; callbacks fill it in."""
    return dbc.CardBody(className="py-2", children=[
        html.Div(id=f"db-{kind}-table-container", className="load-area"),
        html.Div(id=f"db-{kind}-page-controls"),
        html.Div(id=f"db-{kind}-delete-status", className="mt-2"),
    ])


def _section(header, body: list, **column) -> html.Div:
    """One card below the sub-tabs."""
    return html.Div(className="pt-3", children=[
        dbc.Row([dbc.Col([
            dbc.Card([dbc.CardHeader(header), dbc.CardBody(body)], className="mb-3"),
        ], **column)]),
    ])


def _title(text: str) -> html.H6:
    return html.H6(text, className="mb-0 fw-semibold")


def _time_window(kind: str) -> dbc.Row:
    """Choice of a period; a callback shows the dates for a custom one."""
    return dbc.Row([
        dbc.Col([
            dcc.Dropdown(id=f"db-{kind}-timerange", options=EXPORT_TIMERANGE_OPTIONS, value="all",
                         clearable=False, className="mb-2"),
        ], md=6),
        dbc.Col([
            html.Div(id=f"db-{kind}-custom-dates-wrap", children=[date_range_picker(f"db-{kind}-custom-dates")],
                     style={"display": "none"}),
        ], md=6),
    ], className="mb-3")


def _overview() -> dbc.Card:
    return dbc.Card([
        dbc.CardHeader([
            html.H5(icon_text("database", "Table Overview")),
            dbc.Button(icon_text("refresh-cw", "Refresh Stats"), id="db-refresh-stats",
                       color="secondary", outline=True, size="sm"),
        ]),
        # Populated by callback
        dbc.CardBody(html.Div(id="db-stats-row", className="load-area")),
    ], className="mb-3")


def _browse() -> dbc.Card:
    return dbc.Card(className="mt-3", children=[
        dbc.Tabs([
            _tab("News", "newspaper", "db-browse-news", _browser("news")),
            _tab("Predictions", "target", "db-browse-preds", _browser("pred")),
            _tab("Simulations", "flask-conical", "db-browse-sims", _browser("sim")),
        ], id="db-browse-subtabs", active_tab="db-browse-news", className="card-tabs"),
    ])


def _export() -> html.Div:
    return _section(_title("Export Database to .tmu File"), [
        html.P(
            "Select which tables to include in the export. "
            "The file will contain all records along with the local import/export history.",
            className="text-muted small mb-3"
        ),
        # Time window
        dbc.Label("Time Window", className="fw-semibold small"),
        _time_window("export"),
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
    ], md=8)


def _import() -> html.Div:
    return _section(_title("Import from .tmu File"), [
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
            _time_window("import"),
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
    ], md=8)


def _history() -> html.Div:
    return _section([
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
    ], [
        html.Div(id="db-history-table"),
        html.Div(id="db-history-clear-status", className="mt-2"),
    ], width=12)


def create_layout() -> dbc.Container:
    return dbc.Container([
        _overview(),
        dbc.Tabs([
            _tab("Browse", "search", "db-tab-browse", _browse()),
            _tab("Export", "upload", "db-tab-export", _export()),
            _tab("Import", "download", "db-tab-import", _import()),
            _tab("History", "history", "db-tab-history", _history()),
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
