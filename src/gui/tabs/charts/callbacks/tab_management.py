"""Chart tab callbacks: tab management (open/close/switch, new-tab modal, overlay jump)."""

import copy
import re
import uuid

import dash
from dash import ALL, ClientsideFunction, Input, Output, State, callback_context

from src.gui.tabs.charts.chart_options import view_with_level
from src.gui.tabs.charts.overlay_utils import resolve_overlay_chart
from src.gui.utils.ticks import active_tab_state, tab_opened
from src.services.market_data import market_data

from ._shared import _search_entity_symbols

TICKER = re.compile(r"[A-Z0-9^][A-Z0-9.=^&-]{0,19}")


def symbol_options(search: str) -> list[dict]:
    """Symbols from the articles first, then those Yahoo knows; without any, the typed ticker itself."""
    options = {option["value"]: option["label"] for option in _search_entity_symbols(search)}
    found = market_data.find_symbols(search)
    for item in found:
        exchange = f" ({item['exchange']})" if item["exchange"] else ""
        options.setdefault(item["symbol"], f"{item['symbol']} - {item['name']}{exchange}")
    symbol = search.strip().upper()
    if not found and TICKER.fullmatch(symbol):
        options.setdefault(symbol, f"{symbol} - open this ticker")
    return [{"label": label, "value": value} for value, label in options.items()]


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
        price = next((price for item, price in zip(price_ids, prices, strict=True)
                      if (item["group"], item["index"]) == (button["group"], button["index"])), None)
        tabs_data, tab = open_chart(tabs_data, button["tab"], *chart)
        views = view_data if price is None else view_with_level(view_data, tab, price)
        return tabs_data, views, (redraws or 0) + 1, False

    app.clientside_callback(
        "function(tabs, _opened, activeTab) { return activeTab === 'charts' ? tabs : window.dash_clientside.no_update; }",
        Output("open-charts", "data"),
        Input("chart-tabs-store", "data"), tab_opened("charts"), active_tab_state(),
        prevent_initial_call=True,
    )
    app.clientside_callback(ClientsideFunction("charts", "onTabsStored"), Input("chart-tabs-store", "data"))

    # In the browser: of two quick clicks, the later answer of the server undid the other one
    app.clientside_callback(
        ClientsideFunction("charts", "onTabClick"),
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input({"type": "chart-tab-btn", "index": ALL}, "n_clicks"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True,
    )

    app.clientside_callback(
        ClientsideFunction("charts", "onTabClose"),
        Output("chart-tabs-store", "data", allow_duplicate=True),
        Input({"type": "chart-tab-close-btn", "index": ALL}, "n_clicks"),
        State("chart-tabs-store", "data"),
        prevent_initial_call=True,
    )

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
        ClientsideFunction("charts", "onSymbolChosen"),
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
        return symbol_options(search_value)
