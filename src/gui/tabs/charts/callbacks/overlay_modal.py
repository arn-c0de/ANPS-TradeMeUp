"""Chart tab callbacks: overlay modal (brackets / breaks)."""

import re

import dash
from dash import ALL, Input, Output, State, callback_context, html
from dash.exceptions import PreventUpdate

from src.gui.tabs.charts.overlay_lists import charts_with_lines, overlay_accordion
from src.gui.tabs.charts.overlay_utils import (
    OVERLAY_GROUPS,
    create_overlay,
    edit_overlays,
    flatten_overlay_items,
    normalize_overlay_store,
    overlay_price,
    resolve_overlay_chart,
    round_price,
    sync_overlay_chart,
)
from src.gui.tabs.charts.quotes import load_quotes
from src.gui.utils.triggers import parse_component_id

from ._shared import report_failure


def _apply_overlay_item_update(group, price_values, name_values, color_values, visible_values,
                               price_ids, name_ids, color_ids, visible_ids, delete_clicks, delete_ids,
                               overlays_data, tabs_data):
    """Change one field of a stored line, or delete the clicked line."""
    if not callback_context.triggered:
        return dash.no_update

    try:
        trigger_id = parse_component_id(callback_context.triggered[0]["prop_id"])
    except ValueError:
        return dash.no_update

    item_id = trigger_id.get("index")
    tab_id = trigger_id.get("tab")
    action_type = trigger_id.get("type")
    chart = resolve_overlay_chart(tab_id, tabs_data)
    if chart is None or not isinstance(item_id, str):
        return dash.no_update

    def value_by_id(ids, values):
        return next((value for comp_id, value in zip(ids or [], values or [], strict=True)
                     if comp_id.get("index") == item_id and comp_id.get("tab") == tab_id), None)

    if action_type == "overlay-item-delete":
        if not value_by_id(delete_ids, delete_clicks):
            return dash.no_update
        fields = None
    else:
        inputs = {
            "overlay-item-price": ("price", price_ids, price_values),
            "overlay-item-name": ("name", name_ids, name_values),
            "overlay-item-color": ("color", color_ids, color_values),
            "overlay-item-visible": ("visible", visible_ids, visible_values),
        }
        if action_type not in inputs:
            return dash.no_update
        field, ids, values = inputs[action_type]
        value = value_by_id(ids, values)
        if value is None:
            return dash.no_update
        fields = {field: "visible" in value if field == "visible" and isinstance(value, list) else value}
        local = normalize_overlay_store(overlays_data)["tabs"].get(tab_id, {})
        for local_group, item, _price in flatten_overlay_items(local):
            if local_group == group and item.get("id") == item_id and item.get(field) == fields[field]:
                return dash.no_update

    try:
        lines = edit_overlays(chart, [(group, item_id, fields)])
    except Exception as exc:
        report_failure("save the level", exc)
        return dash.no_update
    return sync_overlay_chart(overlays_data, tab_id, tabs_data, chart, lines)


def _register_item_update(app, group: str) -> None:
    """Save changes of the fields in the list of one group."""
    def item(kind: str) -> dict:
        return {"type": f"overlay-item-{kind}", "group": group, "tab": ALL, "index": ALL}

    fields = ("price", "name", "color", "visible")

    @app.callback(
        Output("chart-overlays-store", "data", allow_duplicate=True),
        [*(Input(item(field), "value") for field in fields), Input(item("delete"), "n_clicks")],
        [*(State(item(field), "id") for field in fields), State(item("delete"), "id"),
         State("chart-overlays-store", "data"),
         State("chart-tabs-store", "data")],
        prevent_initial_call=True
    )
    def update_items(price_values, name_values, color_values, visible_values, delete_clicks,
                     price_ids, name_ids, color_ids, visible_ids, delete_ids, overlays_data, tabs_data):
        return _apply_overlay_item_update(
            group, price_values, name_values, color_values, visible_values,
            price_ids, name_ids, color_ids, visible_ids, delete_clicks, delete_ids, overlays_data, tabs_data
        )


def _moved_prices(relayout_data: dict, items: list) -> dict[tuple[str, str], dict]:
    """New prices of the lines that were dragged in the chart, by group and id."""
    changes = {}
    for key, value in relayout_data.items():
        match = re.fullmatch(r"shapes\[(\d{1,6})\]\.y[01]", key)
        if not match or int(match[1]) >= len(items):
            continue
        group, item, current_price = items[int(match[1])]
        item_id = item.get("id")
        if not isinstance(item_id, str):
            continue
        try:
            price = round_price(overlay_price(value))
        except (ValueError, OverflowError):
            continue
        if price != current_price:
            changes[(group, item_id)] = {"price": price}
    return changes


def register_overlay_modal_callbacks(app):
    """Trading overlay modal: open/close, list rendering, add/edit/delete items, shape dragging."""

    @app.callback(
        [Output("trading-overlay-modal", "is_open"),
         Output("overlay-modal-tab-id", "data")],
        [Input("chart-clicked-levels", "data"),
         Input("overlay-modal-close-btn", "n_clicks")],
        prevent_initial_call=True
    )
    def toggle_trading_overlay_modal(clicked, _close):
        """Open overlay modal from a chart panel."""
        if callback_context.triggered_id == "overlay-modal-close-btn":
            return False, None
        if not clicked:
            raise PreventUpdate
        return True, clicked["index"]

    @app.callback(
        [Output("overlay-brackets-container", "children"),
         Output("overlay-breaks-container", "children")],
        [Input("chart-overlays-store", "data"),
         Input("open-charts", "data"),
         Input("overlay-modal-tab-id", "data"),
         Input("trading-overlay-modal", "is_open")],
        prevent_initial_call=True,
    )
    def render_overlay_lists(overlays_data, tabs_data, active_tab_id, is_open):
        """Render grouped bracket/break lists for all charts (active tabs + DB overlays)."""
        if not is_open:
            return dash.no_update, dash.no_update
        tabs = tabs_data.get("tabs", []) if isinstance(tabs_data, dict) else []
        all_charts = charts_with_lines(tabs, overlays_data, active_tab_id)
        if not all_charts:
            empty = html.Div("No charts available.", className="overlay-empty")
            return empty, empty

        # Open the entry of the chart from which the dialog was called
        active_item = [tab.get("symbol") for tab in tabs if active_tab_id and tab.get("id") == active_tab_id][:1]
        quotes = load_quotes(all_charts)
        return tuple(overlay_accordion(all_charts, active_item, group, OVERLAY_GROUPS[group], label, quotes)
                     for group, label in (("brackets", "Bracket"), ("breaks", "Break")))

    @app.callback(
        Output("chart-overlays-store", "data", allow_duplicate=True),
        Input({"type": "overlay-add-btn", "group": ALL, "tab": ALL}, "n_clicks"),
        [State({"type": "overlay-add-btn", "group": ALL, "tab": ALL}, "id"),
         State({"type": "overlay-add-price", "group": ALL, "tab": ALL}, "id"),
         State({"type": "overlay-add-price", "group": ALL, "tab": ALL}, "value"),
         State({"type": "overlay-add-name", "group": ALL, "tab": ALL}, "id"),
         State({"type": "overlay-add-name", "group": ALL, "tab": ALL}, "value"),
         State({"type": "overlay-add-color", "group": ALL, "tab": ALL}, "id"),
         State({"type": "overlay-add-color", "group": ALL, "tab": ALL}, "value"),
         State({"type": "overlay-add-visible", "group": ALL, "tab": ALL}, "id"),
         State({"type": "overlay-add-visible", "group": ALL, "tab": ALL}, "value"),
         State("chart-overlays-store", "data"),
         State("chart-tabs-store", "data")],
        prevent_initial_call=True
    )
    def add_overlay_item(n_clicks, add_btn_ids,
                         price_ids, price_values,
                         name_ids, name_values,
                         color_ids, color_values,
                         visible_ids, visible_values,
                         overlays_data, tabs_data):
        """Add a new bracket/break overlay line for a specific chart."""
        if not callback_context.triggered:
            return dash.no_update

        try:
            trigger_id = parse_component_id(callback_context.triggered[0]["prop_id"])
        except ValueError:
            return dash.no_update

        tab_id = trigger_id.get("tab")
        group = trigger_id.get("group")
        chart = resolve_overlay_chart(tab_id, tabs_data)
        if chart is None or group not in OVERLAY_GROUPS:
            return dash.no_update
        if not any(comp_id == trigger_id and count for comp_id, count in zip(add_btn_ids or [], n_clicks or [], strict=True)):
            return dash.no_update

        def value_for(ids, values):
            for comp_id, value in zip(ids, values, strict=True):
                if comp_id.get("tab") == tab_id and comp_id.get("group") == group:
                    return value
            return None

        price = value_for(price_ids, price_values)
        name = value_for(name_ids, name_values)
        color = value_for(color_ids, color_values)
        visible = value_for(visible_ids, visible_values)

        if price is None:
            return dash.no_update

        try:
            lines = create_overlay(
                chart, group, price=price, name=name or "", color=color or OVERLAY_GROUPS[group],
                visible=isinstance(visible, list) and "visible" in visible,
            )
        except Exception as exc:
            report_failure("add the level", exc)
            return dash.no_update
        return sync_overlay_chart(overlays_data, tab_id, tabs_data, chart, lines)

    for group in ("brackets", "breaks"):
        _register_item_update(app, group)

    @app.callback(
        Output("chart-overlays-store", "data", allow_duplicate=True),
        Input("chart-moved-line", "data"),
        [State("chart-overlays-store", "data"),
         State("chart-tabs-store", "data")],
        prevent_initial_call=True
    )
    def update_overlays_from_chart_drag(moved, overlays_data, tabs_data):
        """Update overlay prices when user drags shapes in the chart."""
        tab_id, relayout_data = (moved or {}).get("tab"), (moved or {}).get("changes") or {}
        chart = resolve_overlay_chart(tab_id, tabs_data)
        if chart is None:
            return dash.no_update
        tab_overlays = normalize_overlay_store(overlays_data)["tabs"].get(tab_id, {})
        changes = _moved_prices(relayout_data, list(flatten_overlay_items(tab_overlays)))
        if not changes:
            return dash.no_update
        try:
            lines = edit_overlays(chart, [(group, item_id, fields) for (group, item_id), fields in changes.items()])
        except Exception as exc:
            report_failure("move the level", exc)
            return dash.no_update
        return sync_overlay_chart(overlays_data, tab_id, tabs_data, chart, lines)
