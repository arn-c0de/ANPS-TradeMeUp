"""Predictions tab: table and the options of its filter."""

import logging
from datetime import UTC, datetime

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import case, cast, desc, func, select
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Session, joinedload

from src.gui.utils.company_logos import company_label
from src.gui.utils.date_filter import in_date_range
from src.gui.utils.decision_style import decision_color, risk_color
from src.gui.utils.icons import direction_icon, icon, icon_text
from src.gui.utils.price_format import percent_change
from src.gui.utils.tables import PAGE_SIZE, hide_on_phones, page_offset, stack_on_phones
from src.gui.utils.time_format import format_time_ago, local_time
from src.models.analysis import SurpriseScore
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.trading_simulation import TradingSimulation
from src.utils.cache import cached_query
from src.utils.json_helpers import ensure_dict
from src.utils.prediction_math import direction_from_probabilities

logger = logging.getLogger(__name__)


# Seconds the options of a filter are reused; they list every entity with rows
_OPTIONS_TTL = 60


def _average_surprise():
    """Mean strength of the surprise in the articles behind a prediction, as a subquery."""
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
    return select(
        func.avg(func.abs(SurpriseScore.surprise_normalized))
    ).select_from(article).join(
        SurpriseScore, SurpriseScore.news_id == cast(article.c.value, UUID)
    ).correlate(Prediction).scalar_subquery()


def _latest_simulations(db: Session, predictions) -> dict:
    """Newest simulation per prediction id; empty if they cannot be read."""
    try:
        simulations = db.scalars(select(TradingSimulation).where(
            TradingSimulation.prediction_id.in_([pred.prediction_id for pred in predictions])
        ).order_by(desc(TradingSimulation.created_at))).all()
    except Exception as sim_error:
        # Table may not exist yet - continue without simulations
        logger.debug(f"Could not load simulations (table may not exist): {sim_error}")
        return {}
    # The last one written for a key wins, so the oldest come first
    return {str(simulation.prediction_id): simulation for simulation in reversed(simulations)}


def _simulation_cells(simulation: TradingSimulation | None) -> tuple[html.Td, html.Td]:
    """Decision and risk."""
    if simulation:
        decision = simulation.decision or "hold"
        decision_display = html.Td(
            dbc.Badge(decision.upper(), color=decision_color(decision), className="decision",
                      title="What the simulation did with play money, no advice. Suggestions are in the Trade tab.")
        )

        risk_score = simulation.risk_score
        if risk_score is None:
            risk_display = html.Td("—", className="text-muted cell-number")
        else:
            risk_display = html.Td(
                f"{risk_score:.2f}",
                className=f"text-{risk_color(risk_score)} cell-number",
                title="Risk score (0-1)"
            )
    else:
        decision_display = html.Td("—", className="text-muted text-center")
        risk_display = html.Td("—", className="text-muted cell-number")
    return decision_display, risk_display


def _performance_cells(pred: Prediction) -> tuple[html.Td, html.Td]:
    """Return and whether the call was right: at the end of the horizon, until then so far."""
    # Access outcome from eager-loaded relationship (no separate query!)
    outcome = pred.outcome[0] if pred.outcome else None

    if outcome and outcome.horizon_return is not None and outcome.horizon_correct is not None:
        return_text, return_color = percent_change(outcome.horizon_return)
        return (
            html.Td([html.Span(return_text, className=return_color), html.Small("at the end", className="text-muted ms-2")],
                    className="cell-number", title="Return over the horizon of the prediction. The details show the live return"),
            html.Td(icon("circle-check", "text-success") if outcome.horizon_correct else icon("circle-x", "text-danger"),
                    className="text-center", title="Result at the end of the horizon"),
        )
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
    else:
        # Not yet loaded
        perf_display = html.Td("—", className="text-muted cell-number",
                              title="Use the refresh button to load")
        result_display = html.Td("—", className="text-muted text-center")
    return perf_display, result_display


def _prediction_row(pred: Prediction, simulation: TradingSimulation | None, is_refreshing: bool) -> html.Tr:
    # Access entity from eager-loaded relationship (no separate query!)
    entity = pred.entity

    # Get direction from probabilities
    # Defensive: handle cases where JSONB is returned as string
    probs = ensure_dict(pred.direction_probabilities, {})
    direction = direction_from_probabilities(probs, "unknown")

    # Get confidence color
    conf_color = "text-success" if pred.confidence and pred.confidence > 0.7 else "text-warning"

    decision_display, risk_display = _simulation_cells(simulation)
    perf_display, result_display = _performance_cells(pred)

    # Apply loading style if this prediction is being refreshed
    row_style = {}  # Remove cursor pointer to allow button clicks on touch devices
    row_class = ""
    if is_refreshing:
        # Darker background and slightly transparent during refresh
        # Also disable hover effect with pointer-events: none
        row_style.update({
            "backgroundColor": "rgba(0, 0, 0, 0.4)",
            "opacity": "0.7",
            "transition": "all 0.3s ease"
        })
        row_class = "refreshing-row"  # CSS class to disable hover

    return html.Tr([
        html.Td(local_time(pred.created_at).strftime("%Y-%m-%d %H:%M") if pred.created_at else "N/A",
                className="text-muted text-nowrap"),
        html.Td(company_label(pred.entity_id, entity.entity_name) if entity else "Unknown",
                className="cell-name"),
        html.Td([direction_icon(direction), " ", direction.upper()], className="text-nowrap"),
        html.Td([html.Span(className="meter", style={"--share": f"{pred.confidence:.0%}"}), f"{pred.confidence:.1%}"]
                if pred.confidence is not None else "N/A",
                className=f"{conf_color} cell-number"),
        decision_display,
        risk_display,
        perf_display,  # Live Return
        result_display,  # Strategy Result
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
    ], style=row_style, className=row_class if row_class else None)


def _table(rows: list[html.Tr]):
    return stack_on_phones(hide_on_phones(dbc.Table([
        html.Thead(html.Tr([
            html.Th("Timestamp"),
            html.Th("Entity"),
            html.Th("Direction"),
            html.Th("Confidence", className="cell-number"),
            html.Th("Decision", title="Simulation decision"),
            html.Th("Risk", title="Composite risk score (0-1)", className="cell-number"),
            html.Th("Performance", title="Use the refresh button to load live data", className="cell-number"),
            html.Th("Result", title="Strategy outcome", className="text-center"),
            html.Th("Horizon"),
            html.Th("Actions")
        ])),
        html.Tbody(rows)
    ], hover=True), "Timestamp", "Decision", "Risk", "Horizon"), "Entity", "Actions")


def filter_predictions(stmt, entity_filter=None, date_range=None, min_confidence=0, horizon="5d", surprise_filter="all"):
    """Limit a statement on predictions to the filters of the tab."""
    stmt = in_date_range(stmt.where(Prediction.horizon == horizon), Prediction.created_at, date_range)
    if entity_filter:
        stmt = stmt.where(Prediction.entity_id.in_(entity_filter))
    if min_confidence > 0:
        stmt = stmt.where(Prediction.confidence >= min_confidence / 100)
    if surprise_filter == "high":
        stmt = stmt.where(_average_surprise() > 0.7)
    elif surprise_filter == "medium":
        stmt = stmt.where(_average_surprise().between(0.4, 0.7))
    elif surprise_filter == "low":
        stmt = stmt.where(_average_surprise() < 0.4)
    return stmt


def get_predictions_table(engine, entity_filter=None, date_range=None, min_confidence=0, horizon='5d', surprise_filter='all', refreshing_prediction_id=None, page=1):
    """One page of the predictions that match the filters, the newest first

    Args:
        engine: Database engine
        entity_filter: List of entity IDs to filter by
        date_range: Tuple of (start_date, end_date)
        min_confidence: Minimum confidence threshold (0-1)
        horizon: Prediction horizon (1d, 5d, 20d)
        surprise_filter: Filter by surprise score ('all', 'high', 'medium', 'low')
        refreshing_prediction_id: ID of prediction currently being refreshed (for visual feedback)
        page: Number of the page, from 1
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
            ).order_by(desc(Prediction.created_at), Prediction.prediction_id)

            stmt = filter_predictions(stmt, entity_filter, date_range, min_confidence, horizon, surprise_filter)
            predictions = db.scalars(stmt.limit(PAGE_SIZE).offset(page_offset(page))).unique().all()

            if not predictions:
                if db.scalar(select(Prediction.prediction_id).limit(1)) is None:
                    return dbc.Alert("No predictions yet. The pipeline makes them from analysed news.", color="info")
                return dbc.Alert("No predictions match the current filters.", color="info")

            simulations = _latest_simulations(db, predictions)
            return _table([
                _prediction_row(pred, simulations.get(str(pred.prediction_id)),
                                str(pred.prediction_id) == str(refreshing_prediction_id or ""))
                for pred in predictions
            ])
    except Exception as e:
        logger.error("Error loading predictions: %s", e, exc_info=True)
        return dbc.Alert(
            icon_text("triangle-alert", "Unable to load predictions. Details are in the server log."),
            color="warning"
        )


@cached_query(key_prefix="predictions:entity_options", ttl=_OPTIONS_TTL, skip_empty=True)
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
