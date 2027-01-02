"""Shared queries for comparing predictions with their realised outcomes."""
from datetime import UTC, datetime

from sqlalchemy import Row, and_, case, func, or_, select
from sqlalchemy.orm import Session

from src.models.predictions import Prediction, PredictionOutcome
from src.services.event_calendar import running_since
from src.services.horizon_outcomes import HORIZON_SESSIONS


def followed_position():
    """What following a prediction means, as a SQL expression: 1 buys, -1 sells, NULL stays out.

    Multiplied with a return of the market, it gives the return of the call.
    """
    def probability(direction):
        return func.coalesce(Prediction.direction_probabilities[direction].as_float(), 0.0)

    up, flat, down = probability("up"), probability("flat"), probability("down")
    return case((and_(up > down, up > flat), 1), (and_(down > up, down > flat), -1))


def still_running(now: datetime | None = None):
    """Condition for predictions whose horizon has not ended."""
    now = now or datetime.now(UTC)
    return and_(
        or_(*(and_(Prediction.horizon == horizon, Prediction.created_at > running_since(horizon, now))
              for horizon in HORIZON_SESSIONS)),
        ~select(PredictionOutcome.outcome_id).where(
            PredictionOutcome.prediction_id == Prediction.prediction_id,
            PredictionOutcome.horizon_return.is_not(None),
        ).exists(),
    )


def recent_model_versions(db: Session, limit: int) -> list[str]:
    """Versions of the models in use, the one with the newest prediction first."""
    return list(db.scalars(
        select(Prediction.model_version)
        .where(Prediction.model_version.is_not(None))
        .group_by(Prediction.model_version)
        .order_by(func.max(Prediction.created_at).desc(), Prediction.model_version)
        .limit(limit)
    ))


def predictions_with_outcomes(db: Session, *criteria, limit: int | None = None) -> list[Row]:
    """Predictions whose horizon has ended, newest first.

    Returns only the columns scoring needs, under the attribute names of
    Prediction, so the helpers in src/utils/prediction_math.py accept the rows.
    ``actual_return`` is the return over the prediction's own horizon, not the
    live value of the same name in PredictionOutcome. Limit a period with
    ``PredictionOutcome.horizon_resolved_at``: by creation date, a 30-day window
    holds almost no finished 20-day predictions.

    Loading whole objects and then their outcomes through an IN list took
    seconds for a few ten thousand predictions, and fails once the list exceeds
    PostgreSQL's limit of 65535 parameters.
    """
    return list(db.execute(
        select(
            Prediction.prediction_id,
            Prediction.entity_id,
            Prediction.model_version,
            Prediction.horizon,
            Prediction.created_at,
            Prediction.confidence,
            Prediction.direction_probabilities,
            Prediction.expected_return,
            PredictionOutcome.horizon_return.label("actual_return"),
        )
        .join(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(PredictionOutcome.horizon_return.is_not(None), *criteria)
        .order_by(Prediction.created_at.desc())
        .limit(limit)
    ).all())
