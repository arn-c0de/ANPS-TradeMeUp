"""Dashboard tab: best predictions."""

import logging
from datetime import UTC, datetime, timedelta

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload

from src.gui.utils.company_logos import company_label
from src.gui.utils.decision_style import decision_color, risk_color
from src.gui.utils.icons import icon_text
from src.gui.utils.time_format import format_time_ago, format_time_left
from src.models.predictions import Prediction, PredictionOutcome
from src.models.trading_simulation import TradingSimulation
from src.utils.cache import cached_query

logger = logging.getLogger(__name__)


_TOP_PERFORMERS_TTL = 30


# How long a prediction is valid. Horizons count trading sessions, and five of
# them take a calendar week.
_HORIZON_VALIDITY = {
    '1d': timedelta(days=1),
    '5d': timedelta(days=7),
    '20d': timedelta(days=28),
}


_TOP_PERFORMER_TIMEFRAMES = {
    '1h': timedelta(hours=1),
    '12h': timedelta(hours=12),
    '24h': timedelta(hours=24),
    '5d': timedelta(days=5),
    '30d': timedelta(days=30),
    '1y': timedelta(days=365),
    'all': timedelta(days=10000),  # Effectively no limit
}


# Periods to try when the chosen one has no results
_WIDER_TIMEFRAMES = {'1h': ('24h', '5d', '30d'), '12h': ('24h', '5d', '30d'), '24h': ('5d', '30d'), '5d': ('30d',)}


@cached_query(key_prefix="dashboard:top_performers", ttl=_TOP_PERFORMERS_TTL)
def _top_performer_rows(engine, timeframe: str, limit: int) -> list[dict]:
    """The best simulation of each entity as plain values, best first."""
    now = datetime.now(UTC)
    cutoff = now - _TOP_PERFORMER_TIMEFRAMES.get(timeframe, timedelta(hours=24))
    with Session(engine) as db:
        # Everything below used to run in Python over every simulation in
        # the timeframe. The database now picks the rows to display.
        has_market_data = or_(
            func.abs(TradingSimulation.actual_return_pct) > 0.001,
            select(PredictionOutcome.outcome_id).where(
                PredictionOutcome.prediction_id == TradingSimulation.prediction_id,
                func.abs(PredictionOutcome.actual_return) > 0.001,
            ).exists(),
        )
        # Valid until prediction date + horizon; unknown horizons never expire
        still_valid = or_(
            TradingSimulation.horizon.not_in(_HORIZON_VALIDITY),
            *(
                and_(TradingSimulation.horizon == horizon,
                     Prediction.created_at >= now - validity)
                for horizon, validity in _HORIZON_VALIDITY.items()
            ),
        )
        # Larger expected gain first, lower risk second (no risk score ranks
        # last). A sell gains from the fall it expects.
        expected_gain = func.abs(TradingSimulation.expected_return_pct)
        risk_rank = func.coalesce(func.nullif(TradingSimulation.risk_score, 0), 1.0)
        best_per_entity = select(
            TradingSimulation.simulation_id,
            expected_gain.label("expected"),
            risk_rank.label("risk"),
        ).join(
            Prediction, TradingSimulation.prediction_id == Prediction.prediction_id
        ).where(
            TradingSimulation.created_at >= cutoff,
            TradingSimulation.decision != 'hold',  # Only active positions
            TradingSimulation.expected_return_pct.isnot(None),
            has_market_data,
            still_valid,
        ).distinct(TradingSimulation.entity_id).order_by(
            TradingSimulation.entity_id,
            expected_gain.desc(),
            risk_rank,
        ).subquery()

        top_sims = db.scalars(
            select(TradingSimulation)
            .join(best_per_entity,
                  TradingSimulation.simulation_id == best_per_entity.c.simulation_id)
            .options(
                joinedload(TradingSimulation.entity),
                joinedload(TradingSimulation.prediction).selectinload(Prediction.outcome),
            )
            .order_by(best_per_entity.c.expected.desc(), best_per_entity.c.risk)
            .limit(min(limit, 10))
        ).all()

        rows = []
        for sim in top_sims:
            prediction = sim.prediction
            outcomes = prediction.outcome if prediction else None
            outcome = outcomes[0] if isinstance(outcomes, list) and outcomes else None
            scored = outcome is not None and outcome.actual_return is not None
            rows.append({
                "entity_id": sim.entity_id,
                "entity_name": sim.entity.entity_name if sim.entity else None,
                "prediction_id": str(sim.prediction_id),
                "decision": sim.decision,
                "expected_return_pct": sim.expected_return_pct,
                "risk_score": sim.risk_score,
                "horizon": sim.horizon,
                "predicted_at": prediction.created_at.isoformat() if prediction else None,
                "actual_return": outcome.actual_return if scored else None,
                "evaluated_at": (outcome.evaluation_timestamp.isoformat()
                                 if scored and outcome.evaluation_timestamp else None),
            })
        return rows


def get_top_performers(engine, timeframe='24h', limit=10):
    """Get top performing simulations with validity check based on horizon"""
    try:
        top_sims, shown = _top_performer_rows(engine, timeframe, limit), timeframe
        if not top_sims:
            # Rather older results, and say so, than an empty card on every weekend
            for shown in _WIDER_TIMEFRAMES.get(timeframe, ()):
                if top_sims := _top_performer_rows(engine, shown, limit):
                    break
        if not top_sims:
            return html.Div([
                html.Div("No results in this period yet", className="text-muted small my-2"),
                html.Div("Buy and sell signals appear here once their price has moved, so not while the exchange is closed.",
                         className="text-muted small"),
            ], className="text-center")

        now = datetime.now(UTC)
        items = [] if shown == timeframe else [
            html.Div(f"Nothing in the last {timeframe}, showing {shown}", className="text-muted small py-1")]
        for i, sim in enumerate(top_sims, 1):
            expected = sim["expected_return_pct"]
            actual_performance = sim["actual_return"]
            risk = sim["risk_score"]
            horizon = sim["horizon"]
            time_ago_str = ""
            if sim["evaluated_at"]:
                time_ago_str = format_time_ago(now - datetime.fromisoformat(sim["evaluated_at"]))

            if sim["predicted_at"] and horizon in _HORIZON_VALIDITY:
                validity_end = datetime.fromisoformat(sim["predicted_at"]) + _HORIZON_VALIDITY[horizon]
                # An elapsed horizon produced a nonsensical positive
                # "N m left" before, because .seconds is never negative.
                time_left_str = format_time_left(validity_end - now)
            else:
                time_left_str = "N/A"

            return_color = "text-success" if expected and expected > 0 else "text-danger"
            actual_color = "text-success" if actual_performance and actual_performance > 0 else "text-danger" if actual_performance and actual_performance < 0 else "text-muted"

            items.append(html.Div([
                html.Span(i, className="text-muted"),
                html.Div([
                    dbc.Button(
                        company_label(sim["entity_id"], sim["entity_name"]),
                        id={"type": "top-perf-detail-btn", "index": sim["prediction_id"]},
                        color="link",
                        title="View prediction details"
                    ),
                    dbc.Badge(sim["decision"].upper(), color=decision_color(sim["decision"]), className="ms-2")
                ], className="rank-name"),
                html.Strong(
                    f"{expected:+.2f}%" if expected is not None else "N/A",
                    className=return_color,
                    title="Expected return"
                ),
                html.Div([
                    html.Span([
                        "Actual ",
                        html.Span(
                            f"{actual_performance:+.2f}%" if actual_performance is not None else "—",
                            className=actual_color
                        ),
                        f" ({time_ago_str})" if time_ago_str else "",
                    ]),
                    html.Span([
                        "Risk ",
                        html.Span(f"{risk:.2f}" if risk is not None else "N/A", className=f"text-{risk_color(risk)}"),
                    ]),
                    html.Span(icon_text("clock", f"{horizon or 'N/A'}, {time_left_str}")),
                ], className="rank-meta"),
            ], className="rank-item"))

        return html.Div(items)

    except Exception as e:
        logger.error("Error loading top performers: %s", e, exc_info=True)
        return html.Div([
            html.Small(icon_text("triangle-alert", "Error loading top performers"), className="text-warning mb-1 d-block", style={"fontSize": "0.75rem"}),
            html.Small("Details are in the server log", className="text-muted", style={"fontSize": "0.65rem"})
        ])
