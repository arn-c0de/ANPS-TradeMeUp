"""Predictions tab: callbacks of the details dialog."""

import logging
import time

import dash
from dash import ALL, Input, Output, State
from dash.exceptions import PreventUpdate
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.gui.helpers.prediction_details import get_prediction_details
from src.gui.utils.triggers import parse_component_id
from src.models.database import engine as _engine
from src.models.predictions import Prediction

logger = logging.getLogger(__name__)


def _find_first_valid_trigger(triggered):
    """Helper to find the first non-empty trigger and extract action + prediction_id

    Returns:
        tuple(action, prediction_id) where action in {'close', 'refresh', 'detail'} or (None, None)
    """
    if not triggered:
        return None, None
    for trigger in triggered:
        prop_id = trigger.get("prop_id", "")
        value = trigger.get("value")
        # Skip falsy clicks (None or 0)
        if value is None or value == 0:
            continue
        if "close-prediction-modal" in prop_id:
            return "close", None
        if "refresh-prediction-detail" in prop_id:
            return "refresh", None
        if ("pred-detail-btn" in prop_id or "sim-detail-btn" in prop_id) and ".n_clicks" in prop_id:
            try:
                return "detail", parse_component_id(prop_id).get("index")
            except Exception as e:
                logger.warning(f"Failed to parse detail button id from trigger: {prop_id}, error: {e}")
                return None, None
    return None, None


def _portfolio_context(capital, currency, risk_adjustment, store) -> dict:
    """Settings of the dashboard if there are any, otherwise the inputs of the simulations tab."""
    store = store if isinstance(store, dict) else {}
    return {
        "portfolio_capital": store.get("capital", 100000 if capital is None else capital),
        "currency": store.get("currency", currency or "USD"),
        "risk_adjustment": store.get("risk_adjustment", risk_adjustment if risk_adjustment is not None else 0.3),
    }


_PORTFOLIO_STATES = [
    State("portfolio-capital-input", "value"),
    State("portfolio-currency-dropdown", "value"),
    State("portfolio-risk-adjustment", "value"),
    State("portfolio-capital-store", "data"),
]


def register_dialog_callbacks(app) -> None:
    @app.callback(
        [Output("prediction-modal", "is_open"),
         Output("prediction-detail-cache", "data"),
         Output("current-prediction-id", "data")],
        [Input({"type": "pred-detail-btn", "index": ALL}, "n_clicks"),
         Input({"type": "sim-detail-btn", "index": ALL}, "n_clicks"),
         Input("close-prediction-modal", "n_clicks"),
         Input("refresh-prediction-detail", "n_clicks")],
        [State("prediction-modal", "is_open"),
         State({"type": "pred-detail-btn", "index": ALL}, "id"),
         State({"type": "sim-detail-btn", "index": ALL}, "id"),
         State("prediction-detail-cache", "data"),
         State("current-prediction-id", "data")],
        prevent_initial_call=True
    )
    def toggle_prediction_modal(detail_clicks, sim_detail_clicks, close_click, refresh_click, is_open, button_ids, sim_button_ids, cached_data, current_pred_id):
        """Open/close prediction detail modal and cache prediction_id"""
        from dash import callback_context
        if not callback_context.triggered:
            return dash.no_update, dash.no_update, dash.no_update

        # Log raw triggers for diagnostics
        try:
            logger.debug(f"toggle_prediction_modal raw triggered: {callback_context.triggered}")
        except Exception:
            logger.exception("Failed to access callback_context.triggered for logging")

        try:
            action, prediction_id = _find_first_valid_trigger(callback_context.triggered)

            logger.debug(f"toggle_prediction_modal parsed action={action}, prediction_id={prediction_id}")

            if not action:
                return dash.no_update, dash.no_update, dash.no_update
            if action == "close":
                return False, dash.no_update, dash.no_update
            if action == "refresh" and current_pred_id:
                return True, {"prediction_id": current_pred_id, "load_performance": True}, current_pred_id
            if action == "detail" and prediction_id:
                logger.info(f"Opening prediction modal for id: {prediction_id}")
                return True, {"prediction_id": prediction_id, "load_performance": True}, prediction_id
            return dash.no_update, dash.no_update, dash.no_update
        except Exception as e:
            logger.exception(f"Unexpected error in toggle_prediction_modal: {e}")
            return dash.no_update, dash.no_update, dash.no_update

    @app.callback(
        [Output("prediction-modal-title", "children", allow_duplicate=True),
         Output("prediction-modal-body", "children", allow_duplicate=True),
         Output("prediction-live-request", "data")],
        Input("prediction-detail-cache", "data"),
        [State("prediction-modal", "is_open"), *_PORTFOLIO_STATES],
        prevent_initial_call=True
    )
    def show_saved_details(cached_data, is_open, *portfolio):
        """Show what the database knows at once; waiting for live prices takes seconds."""
        if not is_open or not cached_data or "prediction_id" not in cached_data:
            raise PreventUpdate
        live = bool(cached_data.get("load_performance"))
        title, body, _ = get_prediction_details(
            _engine, cached_data["prediction_id"], live_pending=live, **_portfolio_context(*portfolio))
        # The time makes every request a new one, also for the same prediction
        request = {"prediction_id": cached_data["prediction_id"], "at": time.time()} if live else None
        return title, body, request

    @app.callback(
        [Output("prediction-modal-title", "children", allow_duplicate=True),
         Output("prediction-modal-body", "children", allow_duplicate=True),
         Output("simulation-sync-trigger", "data", allow_duplicate=True)],
        Input("prediction-live-request", "data"),
        [State("prediction-detail-cache", "data"), State("prediction-modal", "is_open"), *_PORTFOLIO_STATES],
        prevent_initial_call=True
    )
    def show_live_details(request, cached_data, is_open, *portfolio):
        """Replace the saved figures by live ones, for all predictions of the company."""
        prediction_id = (request or {}).get("prediction_id")
        # Closed or moved on to another prediction in the meantime
        if not prediction_id or not is_open or (cached_data or {}).get("prediction_id") != prediction_id:
            raise PreventUpdate

        # Update all predictions for this entity
        try:
            with Session(_engine) as db:
                # Get the prediction to find entity_id
                pred = db.scalar(select(Prediction).where(
                    Prediction.prediction_id == prediction_id
                ).limit(1))

                if pred and pred.entity_id:
                    logger.info(f"Batch-updating all predictions for {pred.entity_id}")

                    from src.services.auto_prediction_processor import auto_processor
                    update_stats = auto_processor.update_all_predictions_for_entity(
                        db,
                        pred.entity_id
                    )

                    logger.info(f"Batch update complete: {update_stats['updated']}/{update_stats['total_found']} predictions updated")
        except Exception as e:
            logger.error(f"Error in batch update: {e}")
            # Continue anyway to show modal

        title, body, sync = get_prediction_details(
            _engine, prediction_id, load_performance=True, **_portfolio_context(*portfolio))
        # If performance was saved or updated, notify the predictions table to refresh
        return title, body, sync if sync is not None else dash.no_update
