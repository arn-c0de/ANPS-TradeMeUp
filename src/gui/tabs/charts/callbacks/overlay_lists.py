"""Chart tab callbacks: bring a bracket or break into view."""

import dash
from dash import ALL, Input, Output, State, callback_context

from src.gui.tabs.charts.chart_options import view_with_level
from src.gui.tabs.charts.overlay_utils import flatten_overlay_items, normalize_overlay_store


def register_overlay_list_callbacks(app):
    """Click on a level in the header of a chart."""

    @app.callback(
        [Output("chart-view-state", "data", allow_duplicate=True),
         Output("chart-redraw", "data")],
        Input({"type": "overlay-list-item", "index": ALL, "overlay_id": ALL}, "n_clicks"),
        [State("chart-overlays-store", "data"),
         State("chart-tabs-store", "data"),
         State("chart-view-state", "data"),
         State("chart-redraw", "data")],
        prevent_initial_call=True,
    )
    def show_overlay_line(n_clicks, overlays_data, tabs_data, view_data, redraws):
        """Widen the price axis of the chart so it includes the clicked line."""
        item, tabs = callback_context.triggered_id, (tabs_data or {}).get("tabs", [])
        tab = next((tab for tab in tabs if item and tab.get("id") == item["index"]), None)
        if tab is None or not callback_context.triggered[0]["value"]:
            return dash.no_update, dash.no_update
        lines = normalize_overlay_store(overlays_data)["tabs"].get(tab["id"], {})
        price = next((price for _, line, price in flatten_overlay_items(lines)
                      if str(line.get("id")) == item["overlay_id"]), None)
        if price is None:
            return dash.no_update, dash.no_update

        return view_with_level(view_data, tab, price), (redraws or 0) + 1
