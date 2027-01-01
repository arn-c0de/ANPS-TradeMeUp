"""Shared query for comparing predictions with their realised outcomes."""
from sqlalchemy import Row, select
from sqlalchemy.orm import Session

from src.models.predictions import Prediction, PredictionOutcome


def predictions_with_outcomes(db: Session, *criteria, limit: int | None = None) -> list[Row]:
    """Predictions that have an outcome row, newest first.

    Returns only the columns scoring needs, under the attribute names of
    Prediction, so the helpers in src/utils/prediction_math.py accept the rows.
    ``actual_return`` is None while the outcome is unresolved.

    Loading whole objects and then their outcomes through an IN list took
    seconds for a few ten thousand predictions, and fails once the list exceeds
    PostgreSQL's limit of 65535 parameters.
    """
    return list(db.execute(
        select(
            Prediction.prediction_id,
            Prediction.model_version,
            Prediction.confidence,
            Prediction.direction_probabilities,
            Prediction.expected_return,
            PredictionOutcome.actual_return,
        )
        .join(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(*criteria)
        .order_by(Prediction.created_at.desc())
        .limit(limit)
    ).all())
