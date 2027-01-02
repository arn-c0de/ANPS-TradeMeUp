"""Chart tab callbacks: saved position of a chart and loading of older bars."""

import copy
import logging

import dash
from dash import ALL, ClientsideFunction, Input, Output, State

from src.gui.tabs.charts.chart_data_manager import get_chart_data_manager
from src.gui.tabs.charts.chart_options import WEEKLY_TIMEFRAMES, chart_timeframe
from src.gui.tabs.charts.panel import fetch_period, is_extended

logger = logging.getLogger(__name__)

# More candles make panning slow; 2Y and 5Y show weeks and reach further back
MAX_BARS = 3000


def register_scroll_callbacks(app):
    """Chart zoom/pan persistence and infinite scroll data loading."""

    # Runs in the browser (price_charts.js): panning needs no round trip to the server
    app.clientside_callback(
        ClientsideFunction("charts", "onRelayout"),
        [Output("chart-view-state", "data", allow_duplicate=True),
         Output("chart-scroll-request", "data"),
         Output("chart-moved-line", "data")],
        Input({"type": "chart-graph", "index": ALL}, "relayoutData"),
        [State("chart-view-state", "data"),
         State("chart-loaded-data-store", "data")],
        prevent_initial_call=True,
    )

    @app.callback(
        Output("chart-loaded-data-store", "data", allow_duplicate=True),
        Input("chart-scroll-request", "data"),
        [State("chart-loaded-data-store", "data"),
         State("chart-tabs-store", "data")],
        prevent_initial_call=True,
    )
    def load_older_bars(request, loaded_data, tabs_data):
        """Fetch the bars before the first one once the left edge comes into view."""
        tab_id = (request or {}).get("tab")
        tab = next((tab for tab in (tabs_data or {}).get("tabs", []) if tab.get("id") == tab_id), None)
        if tab is None:
            return dash.no_update
        symbol, timeframe = tab["symbol"], chart_timeframe(tab)
        store = copy.deepcopy(loaded_data) if loaded_data else {}
        entry = store.setdefault("tabs", {}).get(tab_id)
        extended = is_extended(entry, symbol, timeframe)
        if extended and entry.get("complete"):
            return dash.no_update

        manager = get_chart_data_manager()
        bars = manager.get_cached_data(symbol, timeframe) if extended else None
        if bars is None:
            bars = fetch_period(symbol, timeframe)
        if bars is None:
            return dash.no_update
        older = manager.load_more_historical(symbol, timeframe, bars.index[0])
        if older is None:
            return dash.no_update  # the download failed: the next move tries again
        older = older.dropna(subset=["Open", "High", "Low", "Close"])
        bars = manager.merge(older, bars)
        too_many = timeframe not in WEEKLY_TIMEFRAMES and len(bars) >= MAX_BARS
        manager.update_cached_data(symbol, timeframe, bars)
        store["tabs"][tab_id] = {
            "symbol": symbol, "timeframe": timeframe, "data_points": len(bars),
            "complete": older.empty or too_many,
        }
        return store
