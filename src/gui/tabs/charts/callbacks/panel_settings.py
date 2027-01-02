"""Chart tab callbacks: panel settings modal + misc UI toggles."""

import dash
from dash import ClientsideFunction, Input, Output, State, callback_context
from dash.exceptions import PreventUpdate

from src.gui.tabs.charts.chart_options import CHART_TOGGLES, chart_timeframe, chart_type, is_shown
from src.gui.tabs.charts.layout import PANEL_BUTTONS

# The shared provider singleton, not a per-module instance.


def register_panel_settings_callbacks(app):
    """Panel settings modal, quad panel focus, refresh bridge."""

    @app.callback(
        [Output("panel-settings-modal", "is_open"),
         Output("panel-settings-tab-id", "data"),
         Output("panel-settings-timeframe", "value"),
         Output("panel-settings-chart-type", "value"),
         Output("panel-settings-options", "value")],
        [Input("chart-clicked-settings", "data"),
         Input("panel-settings-cancel-btn", "n_clicks"),
         Input("panel-settings-apply-btn", "n_clicks")],
        State("chart-tabs-store", "data"),
        prevent_initial_call=True
    )
    def toggle_panel_settings_modal(clicked, _cancel, _apply, tabs_data):
        """Open/close panel settings modal and load current settings."""
        if callback_context.triggered_id != "chart-clicked-settings":
            return False, None, dash.no_update, dash.no_update, dash.no_update

        tab_id = (clicked or {}).get("index")
        tab = next((t for t in tabs_data.get("tabs", []) if t["id"] == tab_id), None)
        if tab is None:
            raise PreventUpdate
        options = [name for name in CHART_TOGGLES if is_shown(tab, name)]
        return True, tab_id, chart_timeframe(tab), chart_type(tab), options

    @app.callback(
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input("panel-settings-apply-btn", "n_clicks"),
        [State("panel-settings-tab-id", "data"),
         State("panel-settings-timeframe", "value"),
         State("panel-settings-chart-type", "value"),
         State("panel-settings-options", "value"),
         State("chart-tabs-store", "data")],
        prevent_initial_call=True
    )
    def apply_panel_settings(n_clicks, tab_id, timeframe, kind, options, tabs_data):
        """Apply settings to the selected panel/tab."""
        if not n_clicks or not tab_id:
            return dash.no_update

        tabs = tabs_data.get('tabs', [])

        # Find and update the tab
        for tab in tabs:
            if tab['id'] == tab_id:
                tab['timeframe'] = timeframe
                tab['chart_type'] = kind
                for name in CHART_TOGGLES:
                    tab[f'show_{name}'] = name in (options or [])
                break

        tabs_data['tabs'] = tabs
        return tabs_data

    app.clientside_callback(
        ClientsideFunction("charts", "onTabClick"),
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input({"type": "quad-panel", "index": dash.ALL}, "n_clicks"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True,
    )

    for button, store in PANEL_BUTTONS.items():
        keys = {"chart-news": ("symbol", "where"), "overlay-list-item": ("index", "overlay_id")}.get(button, ("index",))
        app.clientside_callback(
            ClientsideFunction("charts", "onPanelButton"),
            Output(store, "data"),
            Input({"type": button, **dict.fromkeys(keys, dash.ALL)}, "n_clicks"),
            prevent_initial_call=True,
        )

    @app.callback(
        Output("refresh-all-panels", "n_clicks"),
        Input("refresh-all-panels-btn", "n_clicks"),
        State("refresh-all-panels", "n_clicks"),
        prevent_initial_call=True
    )
    def bridge_refresh(btn_clicks, hidden_clicks):
        """Propagate clicks from visible button to global hidden refresh trigger."""
        if not btn_clicks:
            raise PreventUpdate
        return (hidden_clicks or 0) + 1
