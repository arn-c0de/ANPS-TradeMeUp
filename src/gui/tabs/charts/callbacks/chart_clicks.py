"""Chart tab callbacks: clicks inside a chart, reported by price_charts.js."""
import logging

import dash
from dash import Input, Output, State

from src.gui.tabs.charts.overlay_utils import (
    OVERLAY_GROUPS,
    create_overlay,
    resolve_overlay_chart,
    round_price,
    sync_overlay_chart,
)

logger = logging.getLogger(__name__)


def register_chart_click_callbacks(app):
    """Open a prediction from its marker and add a line at the clicked price."""

    @app.callback(
        [Output("prediction-modal", "is_open", allow_duplicate=True),
         Output("prediction-detail-cache", "data", allow_duplicate=True),
         Output("current-prediction-id", "data", allow_duplicate=True)],
        Input("chart-clicked-prediction", "data"),
        prevent_initial_call=True,
    )
    def open_clicked_prediction(click):
        prediction_id = (click or {}).get("id")
        if not prediction_id:
            return dash.no_update, dash.no_update, dash.no_update
        return True, {"prediction_id": prediction_id, "load_performance": True}, prediction_id

    @app.callback(
        Output("chart-overlays-store", "data", allow_duplicate=True),
        Input("chart-clicked-level", "data"),
        [State("chart-overlays-store", "data"),
         State("chart-tabs-store", "data")],
        prevent_initial_call=True,
    )
    def add_clicked_level(click, overlays_data, tabs_data):
        tab_id, price = (click or {}).get("tab"), (click or {}).get("price")
        chart = resolve_overlay_chart(tab_id, tabs_data)
        if chart is None or price is None:
            return dash.no_update
        try:
            lines = create_overlay(chart, "brackets", price=round_price(price), name="",
                                   color=OVERLAY_GROUPS["brackets"], visible=True)
        except Exception as exc:
            logger.warning("Could not add the clicked level (%s)", type(exc).__name__)
            return dash.no_update
        return sync_overlay_chart(overlays_data, tab_id, tabs_data, chart, lines)
