"""Chart tab callbacks: download the bars of the active chart."""
import dash
from dash import Input, Output, State, dcc

from src.gui.tabs.charts.chart_options import chart_timeframe
from src.gui.tabs.charts.panel import is_extended, load_bars

from .toolbar import find_active_tab

COLUMNS = ("Open", "High", "Low", "Close", "Volume")


def bars_csv(tab: dict, loaded: dict | None) -> tuple[str, str] | None:
    """(content, file name) with every loaded bar; 2Y and 5Y contain daily bars."""
    symbol, timeframe = tab["symbol"], chart_timeframe(tab)
    result = load_bars(symbol, timeframe, is_extended(loaded, symbol, timeframe))
    if result is None:
        return None
    bars = result[0]
    bars = bars[[name for name in COLUMNS if name in bars.columns]]
    return bars.to_csv(index_label="Time"), f"{symbol}_{timeframe}.csv"


def register_export_callbacks(app):
    """Button "Download as CSV" in the toolbar."""

    @app.callback(
        Output("chart-csv-download", "data"),
        Input("chart-csv-btn", "n_clicks"),
        [State("chart-tabs-store", "data"),
         State("chart-loaded-data-store", "data")],
        prevent_initial_call=True,
    )
    def download_bars(n_clicks, tabs_data, loaded_data):
        tab = find_active_tab(tabs_data)
        if not n_clicks or tab is None:
            return dash.no_update
        export = bars_csv(tab, ((loaded_data or {}).get("tabs") or {}).get(tab["id"]))
        return dash.no_update if export is None else dcc.send_string(*export)
