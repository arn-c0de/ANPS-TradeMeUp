"""Settings tab: time ranges and deletion of records."""

from datetime import datetime, timedelta

from sqlalchemy import delete, select

from src.models.database import utc_now
from src.models.predictions import Prediction, PredictionOutcome
from src.models.trading_simulation import TradingSimulation

_RANGE_DAYS = {"1d": 1, "7d": 7, "30d": 30, "90d": 90}


def _range_cutoff(time_range):
    """Timezone-aware cutoff for a preset range, or None for "all"/"custom".

    The created_at columns are timestamptz, so a naive datetime.now() would be
    read in the database session's time zone and shift the deleted window.
    """
    days = _RANGE_DAYS.get(time_range)
    return utc_now() - timedelta(days=days) if days else None


def _parse_day(value, end_of_day=False):
    """Date-picker value ("YYYY-MM-DD" or ISO datetime) as an aware datetime; days are local."""
    dt = datetime.fromisoformat(value)
    if end_of_day and len(value) <= 10:
        dt += timedelta(days=1)  # date-only end is inclusive
    return dt if dt.tzinfo else dt.astimezone()


# Tables whose rows point at predictions.prediction_id. They have to be emptied
# first, or PostgreSQL rejects the delete with a foreign-key violation.
_PREDICTION_CHILDREN = (PredictionOutcome, TradingSimulation)


def _delete_predictions(db, *conditions):
    """Delete predictions matching conditions (all if none) plus their outcomes/simulations."""
    prediction_ids = select(Prediction.prediction_id).where(*conditions)
    for model in _PREDICTION_CHILDREN:
        db.execute(delete(model).where(model.prediction_id.in_(prediction_ids)))
    return db.execute(delete(Prediction).where(*conditions)).rowcount
