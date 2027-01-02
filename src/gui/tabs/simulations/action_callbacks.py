"""Simulations tab: callbacks that create, delete and repeat simulations."""

import logging
from datetime import UTC, datetime

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State
from dash.exceptions import PreventUpdate
from sqlalchemy import delete, func, select

from src.gui.components import action_toast
from src.gui.utils.date_filter import keep_preset
from src.gui.utils.icons import icon_text
from src.gui.utils.ticks import live_callback, tab_tick
from src.gui.utils.time_format import day_end, day_start
from src.gui.utils.triggers import component_id_of, parse_component_id
from src.models.database import engine as _engine
from src.models.database import get_scoped_session
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.trading_simulation import TradingSimulation
from src.services.outcome_queries import still_running
from src.utils.activity_logger import activity_logger

from .options import get_prediction_entity_options
from .table import get_simulation_table

logger = logging.getLogger(__name__)


def _dialog_is_open(open_button: str) -> bool:
    """Every other button of a confirmation dialog closes it."""
    triggered = dash.callback_context.triggered
    if not triggered:
        raise PreventUpdate
    return component_id_of(triggered[0]["prop_id"]) == open_button


def _action_result(message: str, failed: bool = False) -> dict:
    """Shown in the toast; the time makes the table load again even for the same message."""
    return {"message": message, "failed": failed, "ts": datetime.now(UTC).isoformat()}


def register_create_callbacks(app) -> None:
    keep_preset(app, "create-sim-date-range")

    # Also runs when the page loads, because the browser remembers the mode
    app.clientside_callback(
        'function(mode) { return {display: mode === "date_range" ? "block" : "none"}; }',
        Output("create-sim-date-range-container", "style"),
        Input("create-sim-mode", "value"),
    )

    @live_callback(
        app,
        Output("create-sim-entity-filter", "options"),
        [tab_tick("simulations"),
         Input("create-sim-date-range", "start_date"),
         Input("create-sim-date-range", "end_date")],
        prevent_initial_call=True,
    )
    def update_create_simulation_entity_options(n, start_date, end_date):
        date_range = (start_date, end_date) if start_date or end_date else None
        return get_prediction_entity_options(_engine, date_range=date_range)

    @app.callback(
        [Output("create-sim-status", "children"),
         Output("sim-filter-sync-store", "data")],
        Input("btn-create-simulations", "n_clicks"),
        [State("create-sim-entity-filter", "value"),
         State("create-sim-mode", "value"),
         State("create-sim-date-range", "start_date"),
         State("create-sim-date-range", "end_date"),
         State("create-sim-horizon-filter", "value"),
         State("create-sim-limit", "value")],
        prevent_initial_call=True
    )
    def create_simulations_from_predictions(n_clicks, entities, mode, start_date, end_date, horizon, limit):
        if not n_clicks:
            return "", dash.no_update
        if limit is None:  # empty or outside of the limits of the field
            return dbc.Alert("Enter a limit from 1 to 500.", color="warning", dismissable=True), dash.no_update
        try:
            from src.simulations.trading_simulator import TradingSimulationEngine
            engine_sim = TradingSimulationEngine()
            date_range = None

            # If mode is "last_n", ignore date range and use limit to get latest predictions
            if mode == "last_n":
                date_range = None
                logger.info(f"Using 'Last N' mode with limit={limit}")
            # Enhanced date range validation and parsing for "date_range" mode
            elif mode == "date_range" and (start_date or end_date):
                try:
                    if start_date:
                        start = datetime.fromisoformat(start_date) if isinstance(start_date, str) else start_date
                        if hasattr(start, "date") and not isinstance(start, datetime):
                            start = day_start(start)
                        elif isinstance(start, datetime) and start.tzinfo is None:
                            start = start.astimezone()
                    else:
                        start = datetime(2020, 1, 1, tzinfo=UTC)  # Default far past

                    if end_date:
                        end = datetime.fromisoformat(end_date) if isinstance(end_date, str) else end_date
                        # The date picker sends a plain day, which belongs to the range
                        end_day = end.date() if isinstance(end, datetime) else end
                        end = day_end(end_day)
                    else:
                        end = datetime.now(UTC)  # Default to now

                    # Validate date range
                    if start > end:
                        return dbc.Alert("Start date must be before end date", color="danger", dismissable=True, duration=5000), dash.no_update

                    date_range = (start, end)
                    logger.info(f"Creating simulations for date range: {start.date()} to {end.date()}")
                except Exception as e:
                    logger.warning(f"Error parsing date range: {e}")
                    return dbc.Alert(f"Invalid date range: {str(e)}", color="warning", dismissable=True, duration=5000), dash.no_update
            stats = engine_sim.create_simulations_from_predictions(
                entity_filter=entities if entities and len(entities) > 0 else None,
                horizon_filter=horizon if horizon != "all" else None,
                date_range=date_range,
                limit=limit
            )
            filter_sync_data = {
                "entities": entities if entities and len(entities) > 0 else None,
                "horizon": horizon if horizon != "all" else None,
                "timestamp": datetime.now(UTC).isoformat()
            }
            return dbc.Alert(
                f"Created {stats['created']} simulations, updated {stats['updated']}, skipped {stats['skipped']}, errors {stats['errors']}",
                color="success" if stats["errors"] == 0 else "warning",
                dismissable=True,
                duration=5000
            ), filter_sync_data
        except Exception as e:
            logger.error(f"Error creating simulations: {e}", exc_info=True)
            return dbc.Alert("The simulations could not be created. Details are in the server log.", color="danger", dismissable=True, duration=5000), dash.no_update


def register_delete_callbacks(app) -> None:
    @app.callback(
        Output("sim-action-result", "data"),
        [Input({"type": "delete-sim", "index": ALL}, "submit_n_clicks"),
         Input("btn-confirm-clear-simulations", "n_clicks")],
        prevent_initial_call=True
    )
    def delete_simulation(confirmed, clear_all_clicks):
        ctx = dash.callback_context
        if not ctx.triggered:
            raise PreventUpdate
        triggered_id = component_id_of(ctx.triggered[0]["prop_id"])
        if triggered_id == "btn-confirm-clear-simulations":
            if not clear_all_clicks:
                raise PreventUpdate
            try:
                with get_scoped_session() as db:
                    count = db.scalar(select(func.count()).select_from(TradingSimulation))
                    db.execute(delete(TradingSimulation))
                    db.commit()
                    remaining = db.scalar(select(func.count()).select_from(TradingSimulation))
                    activity_logger.log_activity(f"Deleted all {count} simulations (remaining: {remaining})", "WARNING")
                return _action_result(f"All {count} simulations were deleted.")
            except Exception as e:
                logger.error(f"Error clearing all simulations: {e}")
                activity_logger.log_activity(f"Error clearing all simulations: {e}", "ERROR")
                return _action_result("The simulations could not be deleted. Details are in the server log.", failed=True)
        # A new table triggers this too, without a confirmed dialog
        if not ctx.triggered[0]["value"]:
            raise PreventUpdate
        try:
            from src.simulations.trading_simulator import TradingSimulationEngine
            simulation_id = parse_component_id(ctx.triggered[0]["prop_id"])["index"]
            if TradingSimulationEngine().delete_simulation(simulation_id):
                return _action_result("The simulation was deleted.")
        except Exception as e:
            logger.error(f"Error deleting simulation: {e}")
        return _action_result("The simulation could not be deleted. Details are in the server log.", failed=True)

    @app.callback(
        Output("sim-action-result", "data", allow_duplicate=True),
        Input({"type": "refresh-sim", "index": ALL}, "n_clicks"),
        prevent_initial_call=True
    )
    def refresh_simulation(_clicks):
        # A new table triggers this too, without a click
        if not dash.callback_context.triggered[0]["value"]:
            raise PreventUpdate
        try:
            from src.simulations.trading_simulator import TradingSimulationEngine
            simulation_id = parse_component_id(dash.callback_context.triggered[0]["prop_id"])["index"]
            if TradingSimulationEngine().refresh_simulation(simulation_id):
                return _action_result("The simulation was calculated again.")
        except Exception as e:
            logger.error(f"Error refreshing simulation: {e}")
        return _action_result("The simulation could not be calculated again. Details are in the server log.", failed=True)

    @app.callback(
        Output("simulations-toast-area", "children"),
        Input("sim-action-result", "data"), prevent_initial_call=True,
    )
    def show_action_result(result):
        if not result:
            raise PreventUpdate
        return action_toast(result["message"], "danger" if result["failed"] else "success", header="Simulations")

    @app.callback(
        Output("modal-clear-all-simulations", "is_open"),
        [Input("btn-clear-all-simulations", "n_clicks"),
         Input("btn-cancel-clear-simulations", "n_clicks"),
         Input("btn-confirm-clear-simulations", "n_clicks")],
        State("modal-clear-all-simulations", "is_open"),
        prevent_initial_call=True
    )
    def toggle_clear_all_simulations_modal(open_clicks, cancel_clicks, confirm_clicks, is_open):
        return _dialog_is_open("btn-clear-all-simulations")


def register_resimulate_callbacks(app) -> None:
    @app.callback(
        Output("modal-resimulate-all-simulations", "is_open"),
        [Input("btn-resimulate-all-simulations", "n_clicks"),
         Input("btn-cancel-resimulate-simulations", "n_clicks"),
         Input("btn-confirm-resimulate-simulations", "n_clicks")],
        State("modal-resimulate-all-simulations", "is_open"),
        prevent_initial_call=True
    )
    def toggle_resimulate_modal(open_clicks, cancel_clicks, confirm_clicks, is_open):
        return _dialog_is_open("btn-resimulate-all-simulations")

    @app.callback(
        [Output("resimulate-status", "children"),
         Output("simulation-table", "children", allow_duplicate=True),
         Output("simulation-sync-trigger", "data", allow_duplicate=True)],  # Notify predictions tab
        Input("btn-confirm-resimulate-simulations", "n_clicks"),
        prevent_initial_call=True
    )
    def resimulate_all_simulations(n_clicks):
        if not n_clicks:
            return "", dash.no_update, dash.no_update
        try:
            from src.simulations.trading_simulator import TradingSimulationEngine

            with get_scoped_session() as db:
                # Only the keys: every simulation is computed anew. Finished ones are history
                simulations = db.execute(select(
                    TradingSimulation.simulation_id, TradingSimulation.prediction_id, TradingSimulation.entity_id,
                ).join(
                    Prediction, Prediction.prediction_id == TradingSimulation.prediction_id
                ).where(still_running())).all()
                total = len(simulations)

                if total == 0:
                    return dbc.Alert(
                        "No simulation is still running, so there is nothing to calculate again.",
                        color="info",
                        dismissable=True,
                        duration=4000
                    ), dash.no_update, dash.no_update

                engine = TradingSimulationEngine()
                updated_count = 0
                error_count = 0
                # One query for all entities, not one per simulation
                entities = {
                    entity.entity_id: entity for entity in db.scalars(select(Entity).where(
                        Entity.entity_id.in_({sim.entity_id for sim in simulations})
                    ))
                }

                # Resimulate each one
                for sim in simulations:
                    try:
                        prediction = db.get(Prediction, sim.prediction_id)
                        entity = entities.get(sim.entity_id)

                        if prediction and entity:
                            # Resimulate with fresh data
                            # Otherwise one row that the database refuses fails all of them
                            with db.begin_nested():
                                updated_sim = engine.simulate_prediction(db, prediction, entity)
                            if updated_sim:
                                updated_count += 1
                            else:
                                error_count += 1
                        else:
                            error_count += 1
                            logger.warning(f"Prediction or entity not found for simulation {sim.simulation_id}")
                    except Exception as e:
                        error_count += 1
                        logger.error(f"Error resimulating {sim.simulation_id}: {e}")

                db.commit()
                activity_logger.log_activity(
                    f"Resimulated {updated_count}/{total} simulations (errors: {error_count})",
                    "INFO"
                )

                # Refresh the table
                new_table = get_simulation_table(_engine)

                # Create sync trigger to notify predictions tab
                sync_trigger = {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "updated_count": updated_count,
                    "total": total
                }

                return dbc.Alert(
                    icon_text("circle-check", f"Successfully resimulated {updated_count} of {total} simulations. Errors: {error_count}"),
                    color="success" if error_count == 0 else "warning",
                    dismissable=True,
                    duration=6000
                ), new_table, sync_trigger

        except Exception as e:
            logger.error(f"Error resimulating all simulations: {e}", exc_info=True)
            activity_logger.log_activity(f"Error resimulating all simulations: {e}", "ERROR")
            return dbc.Alert(
                icon_text("circle-x", "The simulations could not be run again. Details are in the server log."),
                color="danger",
                dismissable=True,
                duration=6000
            ), dash.no_update, dash.no_update
