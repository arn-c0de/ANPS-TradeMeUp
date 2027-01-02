"""Paginated record tables with a delete button per row.

The Databases tab browses news, predictions and simulations in the same way.
Every component id follows from the browser's ``kind``, e.g. ``db-news-page``.
"""
from collections.abc import Callable

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, html

from src.gui.utils.icons import icon, icon_text
from src.gui.utils.ticks import require_active_tab
from src.gui.utils.triggers import parse_component_id


def page_controls(page: int, total: int, page_size: int,
                  prev_id: str, next_id: str, info_id: str) -> html.Div:
    """Prev/next buttons around a "Page 1 / 3 (45 records)" label."""
    total_pages = max(1, (total + page_size - 1) // page_size)
    return html.Div([
        dbc.Button(icon_text("chevron-left", "Prev"), id=prev_id, size="sm", color="secondary",
                   disabled=page == 0, className="me-2"),
        html.Span(f"Page {page + 1} / {total_pages}  ({total} records)",
                  id=info_id, className="text-muted small align-middle"),
        dbc.Button(["Next ", icon("chevron-right")], id=next_id, size="sm", color="secondary",
                   disabled=page >= total_pages - 1, className="ms-2"),
    ], className="d-flex align-items-center mt-2")


def delete_modal(kind: str, title: str, extra_body: list | None = None) -> dbc.Modal:
    """Confirmation dialog; its body is filled in when a row is selected."""
    body = html.Div(id=f"db-{kind}-delete-modal-body")
    return dbc.Modal([
        dbc.ModalHeader(dbc.ModalTitle(title)),
        dbc.ModalBody([body, *extra_body] if extra_body else body),
        dbc.ModalFooter([
            dbc.Button("Cancel", id=f"db-{kind}-delete-cancel", color="secondary",
                       className="me-2"),
            dbc.Button("Delete", id=f"db-{kind}-delete-confirm", color="danger",
                       className=""),
        ])
    ], id=f"db-{kind}-delete-modal", is_open=False, backdrop="static")


def delete_result(message: str | None, page: int | None) -> tuple[dbc.Alert, int]:
    """Outcome of a delete for the status area; ``None`` means it failed.

    Returning the page re-triggers the table, so the deleted row disappears.
    """
    if message:
        alert = dbc.Alert(message, color="success", dismissable=True, duration=4000)
    else:
        alert = dbc.Alert("Delete failed.", color="danger", dismissable=True)
    return alert, page or 0


def register_record_browser(
    app,
    kind: str,
    *,
    fetch_page: Callable[[int], tuple[list[dict], int]],
    page_size: int,
    headers: list[str],
    row_cells: Callable[[dict], list[html.Td]],
    id_field: str,
    empty_text: str,
    delete_body: Callable[[str], object],
) -> None:
    """Register table rendering, pagination and the delete dialog for one kind.

    The delete itself stays with the caller, as each kind cascades differently.
    """

    @app.callback(
        [Output(f"db-{kind}-table-container", "children"),
         Output(f"db-{kind}-page-controls", "children")],
        [Input(f"db-{kind}-page", "data"),
         Input(f"db-{kind}-delete-status", "children"),
         Input("db-browse-subtabs", "active_tab"),
         Input("tabs", "active_tab")],
        prevent_initial_call=True,
    )
    def _render_table(page, _trigger, _active, active_tab):
        require_active_tab(active_tab, "databases")
        page = page or 0
        rows, total = fetch_page(page)
        if not rows and page > 0 and total > 0:
            # The last row of the last page was deleted: show the new last page
            page = (total - 1) // page_size
            rows, total = fetch_page(page)
        if not rows:
            table = html.P(empty_text, className="text-muted")
        else:
            table = dbc.Table([
                html.Thead(html.Tr([html.Th(header) for header in [*headers, ""]])),
                html.Tbody([
                    html.Tr([
                        *row_cells(row),
                        html.Td(
                            dbc.Button(icon("trash-2"), id={"type": f"db-{kind}-del-btn", "index": row[id_field]},
                                       size="sm", color="danger", outline=True, title="Delete"),
                        ),
                    ]) for row in rows
                ]),
            ], bordered=False, hover=True, responsive=True, size="sm",
               className="text-light small")

        controls = page_controls(
            page, total, page_size,
            f"db-{kind}-prev", f"db-{kind}-next", f"db-{kind}-page-info"
        )
        return table, controls

    @app.callback(
        Output(f"db-{kind}-page", "data", allow_duplicate=True),
        [Input(f"db-{kind}-prev", "n_clicks"), Input(f"db-{kind}-next", "n_clicks")],
        State(f"db-{kind}-page", "data"),
        prevent_initial_call=True,
    )
    def _paginate(_prev, _next, page):
        # Re-rendering the buttons also fires this callback, without a click
        trigger = dash.callback_context.triggered[0]
        if not trigger["value"]:
            return dash.no_update
        page = page or 0
        if "prev" in trigger["prop_id"]:
            return max(0, page - 1)
        return page + 1

    @app.callback(
        [Output(f"db-{kind}-delete-modal", "is_open"),
         Output(f"db-{kind}-delete-modal-body", "children"),
         Output(f"db-delete-{kind}-id", "data")],
        [Input({"type": f"db-{kind}-del-btn", "index": dash.ALL}, "n_clicks"),
         Input(f"db-{kind}-delete-cancel", "n_clicks"),
         Input(f"db-{kind}-delete-confirm", "n_clicks")],
        State(f"db-{kind}-delete-modal", "is_open"),
        prevent_initial_call=True,
    )
    def _toggle_delete_modal(del_clicks, _cancel, _confirm, _is_open):
        ctx = dash.callback_context
        if not ctx.triggered:
            return dash.no_update, dash.no_update, dash.no_update
        trigger_id = ctx.triggered[0]["prop_id"]
        if f"db-{kind}-del-btn" in trigger_id and any(del_clicks or []):
            record_id = parse_component_id(trigger_id)["index"]
            return True, delete_body(record_id), record_id
        if "cancel" in trigger_id:
            return False, dash.no_update, None
        if "confirm" in trigger_id:
            return False, dash.no_update, dash.no_update
        return dash.no_update, dash.no_update, dash.no_update
