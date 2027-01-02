"""Chart tab callbacks: toolbar with timeframe, chart type and indicators of the active chart."""
import copy

import dash
from dash import ALL, Input, Output, State, callback_context

from src.gui.tabs.charts.chart_options import (
    INTRADAY_TIMEFRAMES,
    apply_setting,
    chart_timeframe,
    chart_type,
    is_available,
    is_shown,
)

from .render import visible_tabs


def find_active_tab(tabs_data: dict | None) -> dict | None:
    tabs = (tabs_data or {}).get("tabs") or []
    return next((tab for tab in tabs if tab.get("id") == tabs_data.get("active_tab")), tabs[0] if tabs else None)


def setting_button_state(tab: dict | None, button: dict) -> tuple[bool, bool]:
    """(pressed, disabled) of one toolbar button."""
    if tab is None:
        return False, True
    key, value = button["key"], button["value"]
    if key == "timeframe":
        return chart_timeframe(tab) == value, False
    if key == "chart_type":
        return chart_type(tab) == value, False
    available = is_available(tab, value)
    return available and is_shown(tab, value), not available


def register_toolbar_callbacks(app):
    """Apply toolbar clicks to the active chart and show its current settings."""

    @app.callback(
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input({"type": "chart-setting", "key": ALL, "value": ALL}, "n_clicks"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True,
    )
    def change_active_chart(n_clicks, tabs_data):
        button, tab = callback_context.triggered_id, find_active_tab(tabs_data)
        if not any(n_clicks) or not button or tab is None:
            return dash.no_update
        changed = apply_setting(tab, button["key"], button["value"])
        if changed == tab:
            return dash.no_update
        updated = copy.deepcopy(tabs_data)
        updated["tabs"] = [changed if item["id"] == tab["id"] else item for item in updated["tabs"]]
        return updated

    @app.callback(
        [Output({"type": "chart-setting", "key": ALL, "value": ALL}, "active"),
         Output({"type": "chart-setting", "key": ALL, "value": ALL}, "disabled")],
        Input("chart-tabs-store", "data"),
        State({"type": "chart-setting", "key": ALL, "value": ALL}, "id"),
    )
    def show_active_settings(tabs_data, buttons):
        tab = find_active_tab(tabs_data)
        states = [setting_button_state(tab, button) for button in buttons]
        return [pressed for pressed, _ in states], [disabled for _, disabled in states]

    @app.callback(
        Output("chart-update-interval", "interval"),
        [Input("chart-tabs-store", "data"), Input("quad-mode-store", "data")],
    )
    def choose_refresh_interval(tabs_data, quad_data):
        """Every minute while a 1-minute chart is visible, otherwise every 5 minutes."""
        timeframes = {chart_timeframe(tab) for tab in visible_tabs(tabs_data, quad_data)}
        return 60_000 if INTRADAY_TIMEFRAMES[0] in timeframes else 300_000
