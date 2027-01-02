"""Chart tab callbacks: tab management (open/close/switch, new-tab modal, overlay jump)."""

import copy
import re
import uuid

import dash
from dash import ALL, ClientsideFunction, Input, Output, State, callback_context

from src.gui.tabs.charts.chart_options import view_with_level
from src.gui.tabs.charts.overlay_utils import resolve_overlay_chart
from src.gui.utils.triggers import parse_component_id

from ._shared import _search_entity_symbols

TICKER = re.compile(r"[A-Z0-9^][A-Z0-9.=^-]{0,9}")


def open_chart(tabs_data: dict, tab_id: str, symbol: str, timeframe: str) -> tuple[dict, dict]:
    """Activate the chart with this id, or else one of the symbol; adds it if none is open."""
    updated = copy.deepcopy(tabs_data)
    tabs = updated["tabs"]
    tab = next((tab for tab in tabs if tab["id"] == tab_id), None) or next(
        (tab for tab in tabs if tab["symbol"] == symbol), None)
    if tab is None:
        tab = {"id": f"tab-{symbol}-{uuid.uuid4().hex[:8]}", "symbol": symbol, "timeframe": timeframe,
               "chart_type": "candlestick"}
        tabs.append(tab)
    updated["active_tab"] = tab["id"]
    return updated, tab


def register_tab_management_callbacks(app):
    """Tab switching/closing, the new-tab modal, and jumping to charts from overlay lists."""

    @app.callback(
        [Output("chart-tabs-store", "data", allow_duplicate=True),
         Output("chart-view-state", "data", allow_duplicate=True),
         Output("chart-redraw", "data", allow_duplicate=True),
         Output("trading-overlay-modal", "is_open", allow_duplicate=True)],
        Input({"type": "overlay-jump-btn", "group": ALL, "tab": ALL, "index": ALL}, "n_clicks"),
        [State({"type": "overlay-item-price", "group": ALL, "tab": ALL, "index": ALL}, "id"),
         State({"type": "overlay-item-price", "group": ALL, "tab": ALL, "index": ALL}, "value"),
         State("chart-tabs-store", "data"),
         State("chart-view-state", "data"),
         State("chart-redraw", "data")],
        prevent_initial_call=True
    )
    def jump_to_overlay_chart(n_clicks, price_ids, prices, tabs_data, view_data, redraws):
        """Show the chart of a line from the list, with the line in view."""
        button = callback_context.triggered_id
        chart = resolve_overlay_chart(button["tab"], tabs_data) if button and any(n_clicks) else None
        if chart is None:
            return (dash.no_update,) * 4
        price = next((price for item, price in zip(price_ids, prices)
                      if (item["group"], item["index"]) == (button["group"], button["index"])), None)
        tabs_data, tab = open_chart(tabs_data, button["tab"], *chart)
        views = view_data if price is None else view_with_level(view_data, tab, price)
        return tabs_data, views, (redraws or 0) + 1, False

    @app.callback(
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input({"type": "chart-tab-btn", "index": ALL}, "n_clicks"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True
    )
    def switch_chart_tab(n_clicks_list, tabs_data):
        """Switch to clicked tab."""
        if not callback_context.triggered or not any(n_clicks_list):
            return dash.no_update

        # Get the clicked tab ID
        button_id = parse_component_id(callback_context.triggered[0]["prop_id"])
        tab_id = button_id["index"]

        # Verify that the tab exists before switching
        tabs = tabs_data.get('tabs', [])
        if not any(tab.get('id') == tab_id for tab in tabs):
            return dash.no_update

        # Return a copy to avoid reference issues
        updated_data = copy.deepcopy(tabs_data)
        updated_data['active_tab'] = tab_id
        return updated_data

    @app.callback(
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input({"type": "chart-tab-close-btn", "index": ALL}, "n_clicks"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True
    )
    def close_chart_tab(n_clicks_list, tabs_data):
        """Close clicked tab."""
        if not callback_context.triggered or not any(n_clicks_list):
            return dash.no_update

        # Get the clicked tab ID
        button_id = parse_component_id(callback_context.triggered[0]["prop_id"])
        tab_id_to_close = button_id["index"]

        # Don't close if it's the last tab (keep at least one)
        if len(tabs_data.get('tabs', [])) <= 1:
            return dash.no_update

        # Return a copy to avoid reference issues
        updated_data = copy.deepcopy(tabs_data)
        position = next((i for i, t in enumerate(updated_data['tabs']) if t['id'] == tab_id_to_close), 0)
        updated_data['tabs'] = [t for t in updated_data['tabs'] if t['id'] != tab_id_to_close]

        # If we closed the active tab, switch to its neighbor
        if updated_data['active_tab'] == tab_id_to_close:
            if updated_data['tabs']:
                updated_data['active_tab'] = updated_data['tabs'][max(0, position - 1)]['id']
            else:
                updated_data['active_tab'] = None

        return updated_data

    @app.callback(
        [Output("new-tab-modal", "is_open"),
         Output("new-tab-symbol-input", "value"),
         Output("new-tab-timeframe-selector", "value"),
         Output("new-tab-chart-type-selector", "value")],
        [Input("add-chart-tab-btn", "n_clicks"),
         Input("new-tab-cancel-btn", "n_clicks"),
         Input("new-tab-add-btn", "n_clicks")],
        State("new-tab-modal", "is_open"),
        prevent_initial_call=True
    )
    def toggle_new_tab_modal(add_click, cancel_click, add_btn_click, is_open):
        """Toggle new tab modal."""
        if not callback_context.triggered:
            return dash.no_update, dash.no_update, dash.no_update, dash.no_update

        trigger_id = callback_context.triggered[0]['prop_id'].split('.')[0]

        if trigger_id == "add-chart-tab-btn":
            return True, None, '1mo', 'candlestick'
        return False, None, '1mo', 'candlestick'

    @app.callback(
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input("new-tab-add-btn", "n_clicks"),
        [State("new-tab-symbol-input", "value"),
         State("new-tab-timeframe-selector", "value"),
         State("new-tab-chart-type-selector", "value"),
         State("chart-tabs-store", "data")],
        prevent_initial_call=True
    )
    def add_new_chart_tab(n_clicks, symbol, timeframe, chart_type, tabs_data):
        """Add new chart tab."""
        if not n_clicks or not symbol:
            return dash.no_update

        # Create new tab with symbol in ID for better debugging
        new_tab_id = f"tab-{symbol}-{uuid.uuid4().hex[:8]}"
        new_tab = {
            'id': new_tab_id,
            'symbol': symbol,
            'timeframe': timeframe,
            'chart_type': chart_type
        }

        tabs_data['tabs'].append(new_tab)
        tabs_data['active_tab'] = new_tab_id

        return tabs_data

    app.clientside_callback(
        ClientsideFunction("charts", "onTabOrder"),
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input("chart-tab-order", "data"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True,
    )

    app.clientside_callback(
        "symbol => !symbol",
        Output("new-tab-add-btn", "disabled"),
        Input("new-tab-symbol-input", "value"),
    )

    @app.callback(
        Output("new-tab-symbol-input", "options"),
        Input("new-tab-symbol-input", "search_value"),
        prevent_initial_call=True
    )
    def search_new_tab_symbols(search_value):
        """Search for symbols in new tab modal."""
        # Don't clear options when search_value is empty - this prevents resetting the selected value
        if not search_value or len(search_value) < 1:
            return dash.no_update
        options = _search_entity_symbols(search_value)
        # Charts also work for symbols that no article has mentioned yet
        symbol = search_value.strip().upper()
        if TICKER.fullmatch(symbol) and all(option["value"] != symbol for option in options):
            options.append({"label": f"{symbol} - open this ticker", "value": symbol})
        return options
