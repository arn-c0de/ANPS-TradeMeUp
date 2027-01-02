"""
Common callbacks: URL-tab routing, live status.
"""

import json

import dash
from dash import Input, Output, State, html

from src.gui.components import market_schedule_json
from src.gui.tabs.charts.callbacks.tab_management import open_chart
from src.gui.tabs.charts.chart_options import INTRADAY_TIMEFRAMES
from src.gui.utils.routing import VALID_MAIN_TAB_IDS
from src.gui.utils.sync_pill import sync_pill
from src.models.database import utc_now
from src.services.market_hours import EXCHANGES
from src.services.market_indices import index_quotes
from src.services.sync_status import read_sync_status


def register_common_callbacks(app):
    """Register URL-tab routing and live status callbacks."""

    # In the browser: a request would delay every change of the tab
    app.clientside_callback(
        f"""
        function(hash, started, activeTab) {{
            const wanted = (hash || "").replace(/^#+/, "").trim();
            const tab = {json.dumps(sorted(VALID_MAIN_TAB_IDS))}.includes(wanted) ? wanted : "dashboard";
            return tab === activeTab ? window.dash_clientside.no_update : tab;
        }}
        """,
        Output("tabs", "active_tab", allow_duplicate=True),
        Input("url", "hash"),
        Input("url-tab-startup", "n_intervals"),
        State("tabs", "active_tab"),
        prevent_initial_call=True,
    )

    app.clientside_callback(
        """
        function(activeTab, currentHash) {
            const hash = "#" + (activeTab || "dashboard");
            return hash === currentHash ? window.dash_clientside.no_update : hash;
        }
        """,
        Output("url", "hash"),
        Input("tabs", "active_tab"),
        State("url", "hash"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("live-status", "children"),
        Output("sync-status", "children"),
        Input("interval-component", "n_intervals"),
    )
    def update_live_status(n):
        # assets/market_clock.js shows "Offline" when data-answer stops changing
        return html.Div([
            html.Span(className="status-dot"),
            html.Span("Live", className="when-online"),
            html.Span("Offline", className="when-offline"),
        ], className="status-pill", title="Connection to the dashboard server", **{"data-answer": str(n)}), sync_pill(read_sync_status())

    @app.callback(
        Output("market-schedule", "children"),
        Input("market-schedule-interval", "n_intervals"),
        prevent_initial_call=True,
    )
    def update_market_schedule(n):
        return market_schedule_json()

    @app.callback(
        Output("market-quotes", "children"),
        Input("market-quotes-interval", "n_intervals"),
    )
    def update_index_quotes(n):
        return json.dumps(index_quotes(utc_now()))

    @app.callback(
        Output("tabs", "active_tab", allow_duplicate=True),
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input("market-chart-request", "data"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True,
    )
    def open_index_chart(request, tabs_data):
        code = (request or {}).get("code")
        symbol = next((exchange.index_symbol for exchange in EXCHANGES if exchange.code == code), None)
        if symbol is None or not tabs_data:
            return dash.no_update, dash.no_update
        return "charts", open_chart(tabs_data, "", symbol, INTRADAY_TIMEFRAMES[0])[0]
