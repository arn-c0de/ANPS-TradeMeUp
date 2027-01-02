"""Shared query for comparing predictions with their realised outcomes."""
from sqlalchemy import Row, select
from sqlalchemy.orm import Session

from src.models.predictions import Prediction, PredictionOutcome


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
            Prediction.model_version,
            Prediction.horizon,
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
