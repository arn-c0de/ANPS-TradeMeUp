"""
Predictions Tab - View and Filter Predictions
"""

import logging
from datetime import UTC, datetime, timedelta
from queue import Full

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, dcc, html
from dash.exceptions import PreventUpdate
from sqlalchemy import case, cast, desc, func, select
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Session, joinedload

from src.gui.helpers.prediction_details_popup import get_prediction_details
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import direction_icon, icon, icon_text
from src.gui.utils.price_format import percent_change
from src.gui.utils.task_queue import TaskStatus, get_task_queue
from src.gui.utils.ticks import require_active_tab, tab_tick
from src.gui.utils.time_format import format_time_ago
from src.gui.utils.triggers import parse_component_id
from src.models.analysis import SurpriseScore
from src.models.database import engine as _engine
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.trading_simulation import TradingSimulation
from src.services.prediction_performance_service import prediction_performance_service
from src.utils.json_helpers import ensure_dict
from src.utils.prediction_math import direction_from_probabilities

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


def create_layout():
    """Create predictions tab layout"""
    return html.Div([
        dbc.Container([
            dbc.Row([
                dbc.Col([
                    dbc.Card([
                        dbc.CardHeader(html.H5(icon_text("target", "Active Predictions"))),
                        dbc.CardBody([
                            dbc.Row([
                                dbc.Col([
                                    dbc.Label("Entity/Ticker"),
                                    dcc.Dropdown(
                                        id="pred-entity-filter",
                                        multi=True,
                                        placeholder="All entities...",
                                        searchable=True
                                    )
                                ], width=3),
                                dbc.Col([
                                    dbc.Label("Date Range"),
                                    dcc.DatePickerRange(
                                        id="pred-date-filter",
                                        start_date=(datetime.now() - timedelta(days=7)).date(),
                                        end_date=datetime.now().date(),
                                    )
                                ], width=3),
                                dbc.Col([
                                    dbc.Label("Horizon"),
                                    dcc.Dropdown(
                                        id="pred-horizon-filter",
                                        options=[
                                            {'label': '1 Day (Short-term)', 'value': '1d'},
                                            {'label': '5 Days (Swing)', 'value': '5d'},
                                            {'label': '20 Days (Position)', 'value': '20d'}
                                        ],
                                        value='5d',
                                        clearable=False
                                    )
                                ], width=2),
                                dbc.Col([
                                    dbc.Label("Surprise Score"),
                                    dcc.Dropdown(
                                        id="pred-surprise-filter",
                                        options=[
                                            {'label': 'All', 'value': 'all'},
                                            {'label': 'High (>0.7)', 'value': 'high'},
                                            {'label': 'Medium (0.4-0.7)', 'value': 'medium'},
                                            {'label': 'Low (<0.4)', 'value': 'low'}
                                        ],
                                        value='all',
                                        clearable=False
                                    )
                                ], width=2),
                                dbc.Col([
                                    dbc.Label("Min Confidence"),
                                    dcc.Slider(
                                        id="pred-confidence-filter",
                                        min=0, max=100, step=10, value=0,
                                        marks={i: f"{i}%" for i in range(0, 101, 50)}
                                    )
                                ], width=2)
                            ])
                        ], className="filter-bar"),
                        dbc.CardBody([
                            html.Div(
                                id="predictions-table",
                                className="load-area",
                                style={"maxHeight": "calc(100vh - 225px)", "minHeight": "320px", "overflow": "auto"}
                            )
                        ], className="py-1")
                    ])
                ], width=12)
            ]),

            # Note: Shared stores are now in main app.py layout
        ], fluid=True),

        # Toast notifications OUTSIDE container
        dbc.Toast(
            id="refresh-toast",
            header="Performance Update",
            is_open=False,
            dismissable=True,
            icon="info",
            duration=3000,
            style={
                "position": "fixed",
                "top": 66,
                "right": 10,
                "width": 350,
                "zIndex": 9999
            }
        )
    ])


def get_predictions_table(engine, entity_filter=None, date_range=None, min_confidence=0, horizon='5d', surprise_filter='all', refreshing_prediction_id=None):
    """Get predictions table with filters

    Args:
        engine: Database engine
        entity_filter: List of entity IDs to filter by
        date_range: Tuple of (start_date, end_date)
        min_confidence: Minimum confidence threshold (0-1)
        horizon: Prediction horizon (1d, 5d, 20d)
        surprise_filter: Filter by surprise score ('all', 'high', 'medium', 'low')
        refreshing_prediction_id: ID of prediction currently being refreshed (for visual feedback)
    """
    try:
        # CRITICAL: Use a new connection to ensure we bypass any stale transaction state in the connection pool
        # This is essential for seeing data committed by background workers
        with engine.connect() as connection, Session(bind=connection) as db:
            # If refreshing, expire cache to ensure we get fresh data instead of stale cached objects
            if refreshing_prediction_id:
                logger.info(f"Expiring session cache before loading predictions (refreshing: {refreshing_prediction_id})")
                db.expire_all()

            # Use eager loading to fetch entity and outcome in single query (fixes N+1 problem)
            stmt = select(Prediction).options(
                joinedload(Prediction.entity),
                joinedload(Prediction.outcome)
            ).join(
                Entity, Prediction.entity_id == Entity.entity_id
            ).order_by(desc(Prediction.created_at))

            # Filter by selected horizon
            stmt = stmt.where(Prediction.horizon == horizon)

            # Apply filters
            if entity_filter:
                stmt = stmt.where(Prediction.entity_id.in_(entity_filter))

            if date_range and len(date_range) == 2:
                start, end = date_range
                if start:
                    # Convert string to date if needed
                    if isinstance(start, str):
                        start = datetime.fromisoformat(start).date()
                    # Start of day (timezone-aware for PostgreSQL)
                    start_dt = datetime.combine(start, datetime.min.time()).replace(tzinfo=UTC)
                    stmt = stmt.where(Prediction.created_at >= start_dt)
                if end:
                    # Convert string to date if needed
                    if isinstance(end, str):
                        end = datetime.fromisoformat(end).date()
                    # End of day (timezone-aware for PostgreSQL)
                    end_dt = datetime.combine(end, datetime.max.time()).replace(tzinfo=UTC)
                    stmt = stmt.where(Prediction.created_at <= end_dt)

            if min_confidence > 0:
                stmt = stmt.where(Prediction.confidence >= min_confidence / 100)

            if surprise_filter and surprise_filter != 'all':
                # Filter before the limit, otherwise only the newest 200
                # predictions are searched. avg() ignores missing scores.
                # Going from a prediction's few articles to their scores uses
                # idx_surprise_news; the other direction reads every score.
                news_ids = case(
                    (func.jsonb_typeof(Prediction.related_news_ids) == 'array',
                     Prediction.related_news_ids),
                    else_=cast([], JSONB),
                )
                article = func.jsonb_array_elements_text(news_ids).table_valued("value")
                avg_surprise = select(
                    func.avg(func.abs(SurpriseScore.surprise_normalized))
                ).select_from(article).join(
                    SurpriseScore, SurpriseScore.news_id == cast(article.c.value, UUID)
                ).correlate(Prediction).scalar_subquery()
                if surprise_filter == 'high':
                    stmt = stmt.where(avg_surprise > 0.7)
                elif surprise_filter == 'medium':
                    stmt = stmt.where(avg_surprise.between(0.4, 0.7))
                elif surprise_filter == 'low':
                    stmt = stmt.where(avg_surprise < 0.4)

            predictions = db.scalars(stmt.limit(200)).unique().all()

            # Try to load simulations (table may not exist yet)
            simulation_lookup = {}
            try:
                if predictions:
                    prediction_ids = [pred.prediction_id for pred in predictions]
                    simulations = db.scalars(select(TradingSimulation).where(
                        TradingSimulation.prediction_id.in_(prediction_ids)
                    ).order_by(desc(TradingSimulation.created_at))).all()

                    for simulation in simulations:
                        pred_key = str(simulation.prediction_id)
                        if pred_key not in simulation_lookup:
                            simulation_lookup[pred_key] = simulation
            except Exception as sim_error:
                # Table may not exist yet - continue without simulations
                logger.debug(f"Could not load simulations (table may not exist): {sim_error}")

            if not predictions:
                return dbc.Alert("No predictions match the current filters.", color="info")

            rows = []
            for pred in predictions:
                # Access entity from eager-loaded relationship (no separate query!)
                entity = pred.entity

                # Get direction from probabilities
                # Defensive: handle cases where JSONB is returned as string
                probs = ensure_dict(pred.direction_probabilities, {})
                direction = direction_from_probabilities(probs, "unknown")

                # Get confidence color
                conf_color = "text-success" if pred.confidence and pred.confidence > 0.7 else "text-warning"

                # Simulation results (cached lookup)
                simulation = simulation_lookup.get(str(pred.prediction_id))
                if simulation:
                    decision = simulation.decision or "hold"
                    decision_color = {
                        "buy": "success",
                        "sell": "danger",
                        "hold": "secondary"
                    }.get(decision, "secondary")
                    decision_display = html.Td(
                        dbc.Badge(decision.upper(), color=decision_color, className="px-2")
                    )

                    risk_score = simulation.risk_score
                    if risk_score is None:
                        risk_display = html.Td("—", className="text-muted cell-number")
                    else:
                        risk_color = "danger" if risk_score > 0.7 else "warning" if risk_score > 0.4 else "success"
                        risk_display = html.Td(
                            f"{risk_score:.2f}",
                            className=f"text-{risk_color} cell-number",
                            title="Risk score (0-1)"
                        )
                else:
                    decision_display = html.Td("—", className="text-muted text-center")
                    risk_display = html.Td("—", className="text-muted cell-number")

                # Access outcome from eager-loaded relationship (no separate query!)
                outcome = pred.outcome[0] if pred.outcome else None

                if outcome and outcome.actual_return is not None:
                    # Show ONLY saved performance data - NEVER recalculate on refresh
                    # actual_return is already stored as percentage (e.g., -17.03 = -17.03%)
                    return_val = outcome.actual_return

                    logger.debug(f"Showing saved performance for {pred.prediction_id}: return_val={return_val}, outcome.actual_return={outcome.actual_return}")

                    # Format last update time
                    if outcome.evaluation_timestamp:
                        time_str = format_time_ago(datetime.now(UTC) - outcome.evaluation_timestamp)
                        update_info = html.Small(time_str, className="text-muted ms-2")
                    else:
                        update_info = ""

                    return_text, return_color = percent_change(return_val)
                    perf_display = html.Td([
                        html.Span(return_text, className=return_color),
                        update_info
                    ], className="cell-number", title="Saved performance data - use the refresh button to update")

                    # Show result based on saved direction_correct. Before the price
                    # has moved, e.g. while the market is closed, no call is wrong yet.
                    if round(return_val, 2) == 0:
                        result_display = html.Td("—", className="text-muted text-center",
                                                 title="The price has not moved yet")
                    else:
                        result_display = html.Td(
                            icon("circle-check", "text-success") if outcome.direction_correct else icon("circle-x", "text-danger"),
                            className="text-center",
                            title="Saved result - use the refresh button to update"
                        )
                    return_24h_display = html.Td("—", className="text-muted text-center")
                else:
                    # Not yet loaded
                    perf_display = html.Td("—", className="text-muted cell-number",
                                          title="Use the refresh button to load")
                    result_display = html.Td("—", className="text-muted text-center")
                    return_24h_display = html.Td("—", className="text-muted text-center")

                # Apply loading style if this prediction is being refreshed
                row_style = {}  # Remove cursor pointer to allow button clicks on touch devices
                row_class = ""
                is_refreshing = refreshing_prediction_id and str(pred.prediction_id) == str(refreshing_prediction_id)

                if is_refreshing:
                    # Darker background and slightly transparent during refresh
                    # Also disable hover effect with pointer-events: none
                    row_style.update({
                        "backgroundColor": "rgba(0, 0, 0, 0.4)",
                        "opacity": "0.7",
                        "transition": "all 0.3s ease"
                    })
                    row_class = "refreshing-row"  # CSS class to disable hover

                rows.append(html.Tr([
                    html.Td(pred.created_at.strftime("%Y-%m-%d %H:%M") if pred.created_at else "N/A",
                            className="text-muted text-nowrap"),
                    html.Td(company_label(pred.entity_id, entity.entity_name) if entity else "Unknown",
                            className="cell-name"),
                    html.Td([direction_icon(direction), " ", direction.upper()], className="text-nowrap"),
                    html.Td(f"{pred.confidence:.1%}" if pred.confidence is not None else "N/A",
                            className=f"{conf_color} cell-number"),
                    decision_display,
                    risk_display,
                    perf_display,  # Live Return
                    result_display,  # Strategy Result
                    return_24h_display,  # 24h Return
                    html.Td(pred.horizon if pred.horizon else "N/A"),
                    html.Td(html.Div([
                        dbc.Button(
                            icon("loader-circle", "icon-spin") if is_refreshing else icon("refresh-cw"),
                            id={"type": "pred-refresh-btn", "index": str(pred.prediction_id)},
                            size="sm", color="success", outline=True, className="touch-button",
                            title="Refreshing..." if is_refreshing else "Load & Save Performance",
                            disabled=is_refreshing
                        ),
                        dbc.Button(icon("eye"), title="Details",
                                   id={"type": "pred-detail-btn", "index": str(pred.prediction_id)},
                                   size="sm", color="info", outline=True, className="touch-button")
                    ], className="table-actions"))
                ], style=row_style, className=row_class if row_class else None))

            return dbc.Table([
                html.Thead(html.Tr([
                    html.Th("Timestamp"),
                    html.Th("Entity"),
                    html.Th("Direction"),
                    html.Th("Confidence", className="cell-number"),
                    html.Th("Decision", title="Simulation decision"),
                    html.Th("Risk", title="Composite risk score (0-1)", className="cell-number"),
                    html.Th("Performance", title="Use the refresh button to load live data", className="cell-number"),
                    html.Th("Result", title="Strategy outcome", className="text-center"),
                    html.Th("24h", title="24h performance", className="text-center"),
                    html.Th("Horizon"),
                    html.Th("Actions")
                ])),
                html.Tbody(rows)
            ], hover=True)
    except Exception as e:
        return dbc.Alert(
            icon_text("triangle-alert", f"Unable to load predictions: {str(e)}"),
            color="warning"
        )


def get_entity_options(engine):
    """Get available entities for dropdown filter - includes all entities that have predictions"""
    try:
        with Session(engine) as db:
            # Get all entities that have predictions (regardless of entity_type)
            # This includes companies, ETFs, indices, etc.
            entities = db.execute(select(Entity.entity_id, Entity.entity_name).where(
                select(Prediction.prediction_id).where(
                    Prediction.entity_id == Entity.entity_id
                ).exists()
            ).order_by(Entity.entity_name)).all()

            return [
                {'label': f"{e.entity_name} ({e.entity_id})", 'value': e.entity_id}
                for e in entities
            ]
    except Exception:
        return []


def register_callbacks(app):
    """Register predictions tab callbacks."""

    @app.callback(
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
        [Input("pred-entity-filter", "value"),
         Input("pred-date-filter", "start_date"),
         Input("pred-date-filter", "end_date"),
         Input("pred-horizon-filter", "value"),
         Input("pred-surprise-filter", "value"),
         Input("pred-confidence-filter", "value"),
         Input("refresh-loading-state", "data"),
         Input("simulation-sync-trigger", "data"),  # Triggered when simulations update
         Input("tabs", "active_tab")],
        prevent_initial_call=True,
    )
    def update_predictions_table(entities, start_date, end_date, horizon, surprise_filter, min_conf, loading_state, sim_sync, active_tab):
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
            refreshing_prediction_id=refreshing_id
        )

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
         State("pred-confidence-filter", "value")],
        prevent_initial_call=True
    )
    def refresh_prediction_performance(n_intervals, loading_state, horizon, entities, start_date, end_date, surprise_filter, min_conf):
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
            raise PreventUpdate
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
                refreshing_prediction_id=prediction_id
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

    @app.callback(
        [Output("prediction-modal-title", "children", allow_duplicate=True),
         Output("prediction-modal-body", "children", allow_duplicate=True),
         Output("simulation-sync-trigger", "data", allow_duplicate=True)],
        [Input("prediction-detail-cache", "data")],
        [State("prediction-modal", "is_open"),
         State("portfolio-capital-input", "value"),
         State("portfolio-currency-dropdown", "value"),
         State("portfolio-risk-adjustment", "value"),
         State("portfolio-capital-store", "data")],
        prevent_initial_call=True
    )
    def update_modal_content(cached_data, is_open, portfolio_capital, currency, risk_adjustment, portfolio_store):
        """Update modal content from cached prediction_id with portfolio context (handles both predictions and dashboard tabs)"""
        if not is_open or not cached_data or "prediction_id" not in cached_data:
            return dash.no_update, dash.no_update, dash.no_update
        prediction_id = cached_data["prediction_id"]
        load_performance = cached_data.get("load_performance", False)

        # Use portfolio-capital-store if available (dashboard), otherwise use inputs (predictions tab)
        if portfolio_store and isinstance(portfolio_store, dict):
            portfolio_capital = portfolio_store.get("capital", portfolio_capital or 100000)
            currency = portfolio_store.get("currency", currency or "USD")
            risk_adjustment = portfolio_store.get("risk_adjustment", risk_adjustment if risk_adjustment is not None else 0.3)
        else:
            # Use default values if portfolio settings not configured
            portfolio_capital = portfolio_capital or 100000
            currency = currency or "USD"
            risk_adjustment = risk_adjustment if risk_adjustment is not None else 0.3

        # If loading live performance, update all predictions for this entity
        if load_performance:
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
            _engine,
            prediction_id,
            load_performance=load_performance,
            portfolio_capital=portfolio_capital,
            currency=currency,
            risk_adjustment=risk_adjustment
        )
        # If the modal action saved or updated performance, notify the predictions table to refresh
        return title, body, sync if sync is not None else dash.no_update
