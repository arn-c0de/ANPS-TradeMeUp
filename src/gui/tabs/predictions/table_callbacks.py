"""Predictions tab: callbacks of the table and its refresh."""

import logging
from queue import Full

import dash
from dash import ALL, Input, Output, State, html
from dash.exceptions import PreventUpdate

from src.gui.utils.callbacks import safe_callback
from src.gui.utils.date_filter import follow_today, keep_preset
from src.gui.utils.filter_reset import register_filter_reset
from src.gui.utils.key_figures import NO_FIGURES
from src.gui.utils.tables import page_count, page_outputs, register_pages
from src.gui.utils.task_queue import TaskStatus, get_task_queue
from src.gui.utils.ticks import (
    active_tab_state,
    live_callback,
    require_active_tab,
    tab_opened,
    tab_tick,
)
from src.gui.utils.triggers import parse_component_id
from src.models.database import engine as _engine
from src.services.prediction_performance_service import prediction_performance_service

from .figures import load_prediction_figures, prediction_figures
from .table import get_entity_options, get_predictions_table
from .track_record import load_track_record, track_record

logger = logging.getLogger(__name__)


def register_table_callbacks(app) -> None:
    follow_today(app, "pred-date-filter", "predictions")
    keep_preset(app, "pred-date-filter")
    register_filter_reset(app, "pred-reset-filters", "pred-date-filter", 7, {
        "pred-entity-filter": None, "pred-horizon-filter": "5d", "pred-surprise-filter": "all",
        "pred-confidence-filter": 0})
    filters = [Input("pred-entity-filter", "value"), Input("pred-date-filter", "start_date"),
               Input("pred-date-filter", "end_date"), Input("pred-horizon-filter", "value"),
               Input("pred-surprise-filter", "value"), Input("pred-confidence-filter", "value")]
    register_pages(app, "predictions-pages", "predictions-table", filters)
    app.clientside_callback(
        "function(value) { return value ? `Min Confidence: ${value}%` : 'Min Confidence'; }",
        Output("pred-confidence-label", "children"),
        Input("pred-confidence-filter", "value"),
    )

    @live_callback(
        app,
        Output("pred-entity-filter", "options"),
        tab_tick("predictions"),
        prevent_initial_call=True,
    )
    @safe_callback(default_return=[])
    def update_entity_filter_options(n):
        """Update entity filter dropdown options"""
        return get_entity_options(_engine)

    @app.callback(
        Output("predictions-table", "children"),
        [*filters,
         Input("refresh-loading-state", "data"),
         Input("simulation-sync-trigger", "data"),  # Triggered when simulations update
         tab_opened("predictions"),
         Input("predictions-pages", "active_page")],
        active_tab_state(),
        prevent_initial_call=True,
    )
    def update_predictions_table(entities, start_date, end_date, horizon, surprise_filter, min_conf, loading_state, sim_sync, _opened, page, active_tab):
        """Update predictions table with filters (removed interval for performance)"""
        require_active_tab(active_tab, "predictions")
        date_range = (start_date, end_date) if start_date or end_date else None
        refreshing_id = loading_state.get("prediction_id") if loading_state else None
        return get_predictions_table(
            _engine,
            entity_filter=entities,
            date_range=date_range,
            min_confidence=min_conf or 0,
            horizon=horizon or '5d',
            surprise_filter=surprise_filter or 'all',
            refreshing_prediction_id=refreshing_id,
            page=page,
        )

    @live_callback(
        app,
        [Output("predictions-figures", "children"), *page_outputs("predictions-pages")],
        [*filters,
         tab_opened("predictions")],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=(NO_FIGURES, *page_count(0)))
    def update_prediction_figures(entities, start_date, end_date, horizon, surprise_filter, min_conf, _opened):
        data = load_prediction_figures(
            _engine, entity_filter=entities, date_range=(start_date, end_date), min_confidence=min_conf or 0,
            horizon=horizon or "5d", surprise_filter=surprise_filter or "all")
        return prediction_figures(data), *page_count(data["total"])

    @live_callback(
        app,
        Output("predictions-track-record", "children"),
        [Input("pred-entity-filter", "value"), Input("pred-horizon-filter", "value"), tab_opened("predictions")],
        prevent_initial_call=True,
    )
    @safe_callback(default_return=html.Div("The track record could not be loaded.", className="text-warning small"))
    def update_track_record(entities, horizon, _opened):
        return track_record(load_track_record(_engine, horizon or "5d", sorted(entities or [])))

    @app.callback(
        [Output("refresh-loading-state", "data"),
         Output("predictions-table", "children", allow_duplicate=True),
         Output("refresh-toast", "is_open", allow_duplicate=True),
         Output("refresh-toast", "children", allow_duplicate=True),
         Output("refresh-toast", "icon", allow_duplicate=True)],
        [Input({"type": "pred-refresh-btn", "index": ALL}, "n_clicks")],
        [State({"type": "pred-refresh-btn", "index": ALL}, "id"),
         State("pred-horizon-filter", "value"),
         State("pred-entity-filter", "value"),
         State("pred-date-filter", "start_date"),
         State("pred-date-filter", "end_date"),
         State("pred-surprise-filter", "value"),
         State("pred-confidence-filter", "value")],
        prevent_initial_call=True
    )
    def set_refresh_loading_state(refresh_clicks, button_ids, horizon, entities, start_date, end_date, surprise_filter, min_conf):
        """Add refresh task to queue and show loading UI immediately"""
        from dash import callback_context
        # Rows appearing or disappearing also call this. Clearing the state then
        # would load the table twice and forget a refresh that is still running.
        if not callback_context.triggered:
            raise PreventUpdate
        trigger_id = callback_context.triggered[0]["prop_id"]
        trigger_value = callback_context.triggered[0].get("value")
        if trigger_value is None:
            raise PreventUpdate
        if "pred-refresh-btn" in trigger_id and ".n_clicks" in trigger_id:
            prediction_id = parse_component_id(trigger_id).get("index")
            if isinstance(prediction_id, str) and prediction_id:
                queue_mgr = get_task_queue()
                try:
                    task_id = queue_mgr.add_task(
                        "refresh_prediction", prediction_performance_service.calculate_and_save_performance,
                        _engine, prediction_id, priority=1,
                    )
                except Full:
                    return dash.no_update, dash.no_update, True, "Refresh queue is full. Try again shortly.", "warning"
                except RuntimeError:
                    return dash.no_update, dash.no_update, True, "Refresh queue is unavailable.", "warning"
                return {"prediction_id": prediction_id, "task_id": task_id}, dash.no_update, True, "Refreshing performance...", "info"
        return {}, dash.no_update, False, "", "info"

    @app.callback(
        [Output("predictions-table", "children", allow_duplicate=True),
         Output("refresh-toast", "is_open", allow_duplicate=True),
         Output("refresh-toast", "children", allow_duplicate=True),
         Output("refresh-toast", "icon", allow_duplicate=True),
         Output("refresh-loading-state", "data", allow_duplicate=True)],
        [tab_tick("predictions")],
        [State("refresh-loading-state", "data"),
         State("pred-horizon-filter", "value"),
         State("pred-entity-filter", "value"),
         State("pred-date-filter", "start_date"),
         State("pred-date-filter", "end_date"),
         State("pred-surprise-filter", "value"),
         State("pred-confidence-filter", "value"),
         State("predictions-pages", "active_page")],
        prevent_initial_call=True
    )
    def refresh_prediction_performance(n_intervals, loading_state, horizon, entities, start_date, end_date, surprise_filter, min_conf, page):
        """Check task queue and update UI when tasks complete"""
        try:
            if not isinstance(loading_state, dict):
                raise PreventUpdate
            task_id = loading_state.get("task_id")
            prediction_id = loading_state.get("prediction_id")
            if not isinstance(task_id, str) or not isinstance(prediction_id, str):
                raise PreventUpdate
            queue_mgr = get_task_queue()
            status = queue_mgr.get_task_status(task_id)
        except PreventUpdate:
            raise
        except Exception as e:
            logger.error(f"Error in refresh_prediction_performance: {e}", exc_info=True)
            raise PreventUpdate from None
        if status in (TaskStatus.PENDING, TaskStatus.RUNNING):
            raise PreventUpdate
        if status is None:
            return dash.no_update, True, "Refresh status is no longer available.", "warning", {}
        try:
            date_range = (start_date, end_date) if start_date or end_date else None
            table = get_predictions_table(
                _engine,
                entity_filter=entities,
                date_range=date_range,
                min_confidence=min_conf or 0,
                horizon=horizon or '5d',
                surprise_filter=surprise_filter or 'all',
                # Show refreshing state for the specific prediction to force visible reload
                refreshing_prediction_id=prediction_id,
                page=page,
            )
            toast_msg = ""
            toast_icon = "info"
            if status == TaskStatus.COMPLETED:
                result = queue_mgr.get_task_result(task_id)
                if not isinstance(result, dict):
                    toast_msg = "Refresh result is no longer available."
                    toast_icon = "warning"
                elif result.get("status") != "success":
                    toast_msg = f"Performance not updated: {result.get('error', 'unknown error')}"
                    toast_icon = "danger"
                else:
                    toast_msg = f"Performance updated: {result.get('total_return_pct', 0):+.2f}%"
                    toast_icon = "success"
            elif status == TaskStatus.FAILED:
                toast_msg = "Error updating performance"
                toast_icon = "danger"
            elif status == TaskStatus.CANCELLED:
                toast_msg = "Task cancelled"
                toast_icon = "warning"
            return table, True, toast_msg, toast_icon, {}
        except Exception as e:
            logger.error(f"Error updating UI after task completion: {e}", exc_info=True)
            return dash.no_update, True, "Error displaying results", "danger", {}
