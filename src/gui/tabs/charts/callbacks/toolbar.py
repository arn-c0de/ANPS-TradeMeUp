"""Chart tab callbacks: toolbar with timeframe, chart type and indicators of the active chart."""
from dash import ALL, ClientsideFunction, Input, Output, State

from src.gui.tabs.charts.chart_options import (
    INTRADAY_TIMEFRAMES,
    chart_timeframe,
    chart_type,
    is_available,
    is_shown,
)
from src.gui.utils.ticks import tab_opened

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

    app.clientside_callback(
        ClientsideFunction("charts", "onSetting"),
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input({"type": "chart-setting", "key": ALL, "value": ALL}, "n_clicks"),
        [State("chart-tabs-store", "data"), State("chart-toggle-defaults", "data")],
        prevent_initial_call=True,
    )

    @app.callback(
        [Output({"type": "chart-setting", "key": ALL, "value": ALL}, "active"),
         Output({"type": "chart-setting", "key": ALL, "value": ALL}, "disabled")],
        [Input("chart-tabs-store", "data"), tab_opened("charts")],
        State({"type": "chart-setting", "key": ALL, "value": ALL}, "id"),
        prevent_initial_call=True,
    )
    def show_active_settings(tabs_data, _opened, buttons):
        tab = find_active_tab(tabs_data)
        states = [setting_button_state(tab, button) for button in buttons]
        return [pressed for pressed, _ in states], [disabled for _, disabled in states]

    @app.callback(
        Output("chart-update-interval", "interval"),
        [Input("chart-tabs-store", "data"), Input("quad-mode-store", "data"), tab_opened("charts")],
        prevent_initial_call=True,
    )
    def choose_refresh_interval(tabs_data, quad_data, _opened):
        """Every minute while a 1-minute chart is visible, otherwise every 5 minutes."""
        timeframes = {chart_timeframe(tab) for tab in visible_tabs(tabs_data, quad_data)}
        return 60_000 if INTRADAY_TIMEFRAMES[0] in timeframes else 300_000
