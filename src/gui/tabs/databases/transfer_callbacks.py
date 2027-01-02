"""Databases tab: callbacks of export, import and their history."""

import logging
from datetime import datetime

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

from src.gui.utils.ticks import active_tab_state, require_active_tab, tab_opened

from .history import _HISTORY_LOCK, _load_history, _save_history
from .tables import _MODEL_MAP, _TABLE_ORDER_EXPORT
from .transfer import _execute_import, _export_db, _parse_import_file, _sanitise_str

logger = logging.getLogger(__name__)


def register_export_callbacks(app) -> None:
    # ── export custom date picker visibility ──────────────────────────────────
    @app.callback(
        Output("db-export-custom-dates-wrap", "style"),
        Input("db-export-timerange", "value"),
        prevent_initial_call=True,
    )
    def _toggle_export_dates(val):
        return {"display": "block"} if val == "custom" else {"display": "none"}

    # ── export select/clear all ───────────────────────────────────────────────
    @app.callback(
        Output("db-export-tables", "value"),
        [Input("db-export-select-all", "n_clicks"),
         Input("db-export-clear-all", "n_clicks")],
        prevent_initial_call=True,
    )
    def _toggle_export_tables(sel, clr):
        triggered = dash.callback_context.triggered[0]["prop_id"]
        if "select-all" in triggered:
            return _TABLE_ORDER_EXPORT
        return []

    # ── export download ───────────────────────────────────────────────────────
    @app.callback(
        [Output("db-export-download", "data"),
         Output("db-export-status", "children")],
        Input("db-export-btn", "n_clicks"),
        [State("db-export-tables", "value"),
         State("db-export-timerange", "value"),
         State("db-export-custom-dates", "start_date"),
         State("db-export-custom-dates", "end_date")],
        prevent_initial_call=True,
    )
    def _do_export(n_clicks, selected_tables, timerange, custom_start, custom_end):
        if not n_clicks:
            return dash.no_update, dash.no_update
        if not selected_tables:
            return dash.no_update, dbc.Alert("Select at least one table.", color="warning")
        try:
            content, stats = _export_db(selected_tables, timerange, custom_start, custom_end)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            suffix = "" if timerange == "all" else f"_{timerange}"
            filename = f"trademeup_export{suffix}_{ts}.tmu"
            total = sum(stats.values())
            status = dbc.Alert(
                f"Export ready: {len(stats)} tables, {total} total records.",
                color="success", dismissable=True
            )
            return dcc.send_string(content, filename), status
        except ValueError as exc:
            return dash.no_update, dbc.Alert(f"Export failed: {exc}", color="danger")
        except Exception as exc:
            logger.warning("Database export failed (%s)", type(exc).__name__)
            return dash.no_update, dbc.Alert("Database export failed.", color="danger")


def register_import_callbacks(app) -> None:
    # ── import upload + preview ───────────────────────────────────────────────
    @app.callback(
        [Output("db-import-preview", "children"),
         Output("db-import-parsed", "data"),
         Output("db-import-mode-section", "style")],
        Input("db-import-upload", "contents"),
        State("db-import-upload", "filename"),
        prevent_initial_call=True,
    )
    def _handle_upload(contents, filename):
        if not contents:
            return html.Div(), None, {"display": "none"}
        obj, err = _parse_import_file(contents)
        if err:
            return (
                dbc.Alert(err, color="danger"),
                None,
                {"display": "none"},
            )
        stats = {table: len(rows) for table, rows in obj["data"].items() if table in _MODEL_MAP}
        history = obj.get("import_history")
        history = [event for event in history[-100:] if isinstance(event, dict)] if isinstance(history, list) else []
        preview = dbc.Card([
            dbc.CardHeader(html.H6("File Preview", className="mb-0 fw-semibold")),
            dbc.CardBody([
                dbc.Row([
                    dbc.Col([
                        html.P([html.Strong("Exported at: "), _sanitise_str(obj.get("exported_at", "?"), 32)], className="small mb-1"),
                        html.P([html.Strong("Hostname: "), _sanitise_str(obj.get("hostname", "?"), 64)], className="small mb-1"),
                        html.P([html.Strong("App version: "), _sanitise_str(obj.get("app_version", "?"), 32)], className="small mb-1"),
                        html.P([html.Strong("Format version: "), obj.get("format_version", "?")], className="small mb-3"),
                    ]),
                ]),
                html.H6("Records in this file:", className="small fw-semibold mb-2"),
                dbc.Row([
                    dbc.Col(
                        html.Div([
                            html.Span(f"{tbl}: ", className="text-muted small"),
                            html.Span(str(stats.get(tbl, 0)), className="fw-bold small"),
                        ], className="mb-1"),
                        md=4
                    )
                    for tbl in _TABLE_ORDER_EXPORT if tbl in stats
                ]),
                html.Hr() if history else html.Div(),
                html.H6(f"Embedded history ({len(history)} events):", className="small fw-semibold mb-2") if history else html.Div(),
                dbc.Table([
                    html.Thead(html.Tr([html.Th("Date"), html.Th("Type"), html.Th("Host"), html.Th("Notes")])),
                    html.Tbody([
                        html.Tr([
                            html.Td(_sanitise_str(e.get("timestamp", ""), 19), className="small"),
                            html.Td(_sanitise_str(e.get("event_type", ""), 32), className="small"),
                            html.Td(_sanitise_str(e.get("hostname", ""), 64), className="small"),
                            html.Td(_sanitise_str(e.get("notes", ""), 60), className="small text-muted"),
                        ]) for e in history
                    ])
                ], bordered=False, hover=True, size="sm", responsive=True,
                   className="text-light small") if history else html.P("No embedded history.", className="text-muted small"),
            ])
        ], className="rounded-3 border-0 shadow-sm mb-3")

        return preview, obj, {"display": "block"}

    # ── toggle import custom dates ────────────────────────────────────────────
    @app.callback(
        Output("db-import-custom-dates-wrap", "style"),
        Input("db-import-timerange", "value"),
        prevent_initial_call=True,
    )
    def _toggle_import_dates(val):
        return {"display": "block"} if val == "custom" else {"display": "none"}

    # ── toggle replace warning ────────────────────────────────────────────────
    @app.callback(
        Output("db-import-replace-warning", "style"),
        Input("db-import-mode", "value"),
        prevent_initial_call=True,
    )
    def _toggle_replace_warning(mode):
        return {"display": "block"} if mode == "replace" else {"display": "none"}

    # ── execute import ────────────────────────────────────────────────────────
    @app.callback(
        Output("db-import-result", "children"),
        Input("db-import-confirm-btn", "n_clicks"),
        [State("db-import-parsed", "data"),
         State("db-import-mode", "value"),
         State("db-import-timerange", "value"),
         State("db-import-custom-dates", "start_date"),
         State("db-import-custom-dates", "end_date")],
        prevent_initial_call=True,
    )
    def _do_import(n_clicks, parsed, mode, timerange, custom_start, custom_end):
        if not n_clicks or not parsed:
            return dash.no_update
        result = _execute_import(parsed, mode or "merge", timerange or "all", custom_start, custom_end)
        errors = result.get("errors", [])
        results = result.get("results", {})
        total = sum(results.values())
        rows = [
            html.Tr([html.Td(tbl, className="small"), html.Td(str(cnt), className="small fw-bold")])
            for tbl, cnt in results.items()
        ]
        children = [
            dbc.Alert(
                f"{total} new records inserted, existing ones kept." if results and mode != "replace" else f"{total} records inserted." if results else "No records imported.",
                color="success" if results else "warning", dismissable=True
            ),
            dbc.Table([
                html.Thead(html.Tr([html.Th("Table"), html.Th("Inserted")])),
                html.Tbody(rows),
            ], bordered=False, size="sm", responsive=True, className="text-light small mt-2") if rows else html.Div(),
        ]
        if errors:
            children.append(dbc.Alert([
                html.Strong(f"{len(errors)} error(s) (first 5 shown):"),
                html.Ul([html.Li(e, className="small") for e in errors[:5]])
            ], color="warning", dismissable=True))
        return html.Div(children)


def register_history_callbacks(app) -> None:
    # ── history tab ───────────────────────────────────────────────────────────
    @app.callback(
        Output("db-history-table", "children"),
        [Input("db-history-refresh", "n_clicks"),
         Input("db-history-clear-status", "children"),
         Input("db-main-tabs", "active_tab"),
         tab_opened("databases")],
        active_tab_state(),
        prevent_initial_call=True,
    )
    def _render_history(_refresh, _clear, active_main, _opened, active_tab):
        require_active_tab(active_tab, "databases")
        events = _load_history()
        if not events:
            return html.P("No import/export history yet.", className="text-muted")
        rows = []
        for e in reversed(events):
            stats = e.get("stats", {})
            stats_str = ", ".join(f"{k}: {v}" for k, v in stats.items() if not k.startswith("_"))
            rows.append(html.Tr([
                html.Td(e.get("timestamp", "")[:19], className="small font-monospace"),
                html.Td(
                    dbc.Badge(e.get("event_type", ""), color="primary" if e.get("event_type") == "export" else "success"),
                ),
                html.Td(e.get("hostname", ""), className="small"),
                html.Td(stats_str[:80], className="small text-muted"),
                html.Td(e.get("notes", "")[:60], className="small text-muted"),
            ]))
        return dbc.Table([
            html.Thead(html.Tr([
                html.Th("Timestamp"), html.Th("Type"), html.Th("Host"),
                html.Th("Stats"), html.Th("Notes"),
            ])),
            html.Tbody(rows),
        ], bordered=False, hover=True, responsive=True, size="sm",
           className="text-light")

    @app.callback(
        Output("db-history-clear-status", "children"),
        Input("db-history-clear-btn", "submit_n_clicks"),
        prevent_initial_call=True,
    )
    def _clear_history(n_clicks):
        if not n_clicks:
            return dash.no_update
        try:
            with _HISTORY_LOCK:
                _save_history([])
        except OSError:
            return dbc.Alert("History could not be cleared.", color="danger", dismissable=True)
        return dbc.Alert("History cleared.", color="info", dismissable=True, duration=3000)
