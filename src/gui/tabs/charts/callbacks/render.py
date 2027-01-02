"""Chart tab callbacks: chart display rendering."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, Patch, State, callback_context, html

from src.gui.tabs.charts.chart_options import chart_type
from src.gui.tabs.charts.overlay_utils import flatten_overlay_items
from src.gui.tabs.charts.panel import chart_panel, panel_class
from src.gui.utils.ticks import active_tab_state, tab_opened
from src.services.market_data import market_data

# Number of charts in each view
VIEW_PANELS = {"single": 1, "split-h": 2, "split-v": 2, "quad": 4}


def view_mode(quad_data: dict | None) -> str:
    """Selected view. Sessions from before the split views only stored ``enabled``."""
    data = quad_data or {}
    mode = data.get("mode", "quad" if data.get("enabled") else "single")
    return mode if mode in VIEW_PANELS else "single"


def visible_tabs(tabs_data: dict | None, quad_data: dict | None) -> list[dict]:
    """Charts shown in the current view. The active one is always among them."""
    tabs = (tabs_data or {}).get("tabs") or []
    if not tabs:
        return []
    active = next((tab for tab in tabs if tab["id"] == tabs_data.get("active_tab")), tabs[0])
    shown = tabs[:VIEW_PANELS[view_mode(quad_data)]]
    return shown if active in shown else [*shown[:-1], active]


# After these, every chart needs new prices or its saved position
REDRAW_ALL = {"refresh-all-panels", "chart-update-interval", "chart-redraw", "opened-charts"}


def panel_key(tab: dict, overlays: dict | None, loaded: dict | None, symbols: list[str]) -> str:
    """Changes whenever the chart has to be drawn again, apart from new prices."""
    lines = [(group, item) for group, item, _ in flatten_overlay_items(overlays or {})]
    content = [tab, lines, loaded, symbols if chart_type(tab) == "compare" else None]
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()[:16]


def register_render_callbacks(app):
    """Main chart display rendering."""

    @app.callback(
        [Output("chart-display-area", "children"),
         Output("chart-drawn", "data")],
        [Input("chart-tabs-store", "data"),
         Input("quad-mode-store", "data"),
         Input("chart-overlays-store", "data"),
         Input("layout-preset-dropdown", "value"),
         Input("refresh-all-panels", "n_clicks"),
         Input("chart-update-interval", "n_intervals"),
         Input("chart-loaded-data-store", "data"),
         Input("chart-redraw", "data"),
         tab_opened("charts")],
        # Only read: redrawing after every pan would interrupt the gesture
        [active_tab_state(),
         State("chart-view-state", "data"),
         State("chart-drawn", "data")],
        prevent_initial_call=True,
    )
    def render_chart_display(tabs_data, quad_data, overlays_data, preset, _refresh, _tick, loaded_data, _redraw,
                             _opened, active_main_tab, view_data, drawn):
        """Draw the charts of the current view while the charts tab is open.

        If the same charts stay visible, only the changed ones are replaced.
        """
        if active_main_tab != "charts":
            return dash.no_update, dash.no_update
        shown = visible_tabs(tabs_data, quad_data)
        if not shown:
            return dbc.Alert("No charts open. Click \"New\" to add one.", color="info", className="mt-3"), None

        if callback_context.triggered_id == "refresh-all-panels":
            for symbol in {tab["symbol"] for tab in shown}:
                market_data.forget_symbol(symbol)

        symbols = [tab["symbol"] for tab in tabs_data["tabs"]]
        overlays, views, loaded = (((store or {}).get("tabs") or {}) for store in (overlays_data, view_data, loaded_data))

        def panel(tab):
            return chart_panel(
                tab, overlays=overlays.get(tab["id"]), view=views.get(tab["id"]), loaded=loaded.get(tab["id"]),
                symbols=symbols, selectable=len(shown) > 1, active=tab["id"] == tabs_data.get("active_tab"),
            )

        mode = view_mode(quad_data) if len(shown) > 1 else "single"
        state = {
            "ids": [tab["id"] for tab in shown], "active": tabs_data.get("active_tab"),
            "grid": f"chart-grid {mode} {preset or 'equal'} panels-{len(shown)}",
            "keys": [panel_key(tab, overlays.get(tab["id"]), loaded.get(tab["id"]), symbols) for tab in shown],
        }
        triggers = {name.rpartition(".")[0] for name in callback_context.triggered_prop_ids}
        complete = not drawn or not triggers or bool(triggers & REDRAW_ALL) or drawn["ids"] != state["ids"]
        if not complete and drawn == state:
            return dash.no_update, dash.no_update

        outdated = [i for i in range(len(shown)) if complete or drawn["keys"][i] != state["keys"][i]]
        # Most of the time is spent waiting for quotes
        with ThreadPoolExecutor(max_workers=len(shown)) as pool:
            panels = list(pool.map(panel, [shown[i] for i in outdated]))
        if complete:
            return html.Div(panels, className=state["grid"]), state

        grid = Patch()
        grid["props"]["className"] = state["grid"]
        for i, tab in enumerate(shown):
            if i in outdated:
                grid["props"]["children"][i] = panels[outdated.index(i)]
            else:
                grid["props"]["children"][i]["props"]["className"] = panel_class(len(shown) > 1, tab["id"] == state["active"])
        return grid, state
