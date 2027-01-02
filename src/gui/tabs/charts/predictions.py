"""Predictions of the agents, placed on the bars of a price chart."""
import logging
from datetime import datetime

import pandas as pd
from sqlalchemy import select

from src.models.database import get_scoped_session
from src.models.predictions import Prediction, PredictionOutcome
from src.utils.prediction_math import direction_from_probabilities

logger = logging.getLogger(__name__)

MAX_PREDICTIONS = 500
MAX_HOVER_LINES = 6


def load_predictions(symbol: str, since: datetime) -> list[dict]:
    """Newest predictions for a symbol; empty if the database is unavailable."""
    query = (
        select(
            Prediction.prediction_id, Prediction.timestamp, Prediction.horizon, Prediction.direction_probabilities,
            Prediction.confidence, Prediction.calibrated_confidence, PredictionOutcome.horizon_correct,
        )
        .outerjoin(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(Prediction.entity_id == symbol, Prediction.timestamp >= since)
        .order_by(Prediction.timestamp.desc())
        .limit(MAX_PREDICTIONS)
    )
    try:
        with get_scoped_session() as db:
            return [
                {
                    "id": str(row.prediction_id),
                    "time": row.timestamp,
                    "horizon": row.horizon,
                    "direction": direction_from_probabilities(row.direction_probabilities),
                    "confidence": row.confidence if row.calibrated_confidence is None else row.calibrated_confidence,
                    "correct": row.horizon_correct,
                }
                for row in db.execute(query)
            ]
    except Exception as exc:
        logger.warning("Could not load predictions for the chart (%s)", type(exc).__name__)
        return []


def bar_positions(times: list, index: pd.DatetimeIndex, inside_bars: bool) -> list[int]:
    """Bar to which each time belongs.

    Minute and week bars start at their label and contain the time (``inside_bars``).
    Otherwise it is the day, or the next one if the market was closed.
    """
    stamps = pd.DatetimeIndex(pd.to_datetime(times, utc=True))
    bars = index
    if bars.tz is None:
        stamps = stamps.tz_localize(None)
    else:
        stamps = stamps.tz_convert(bars.tz)
    if inside_bars:
        positions = bars.searchsorted(stamps, side="right") - 1
    else:
        positions = bars.normalize().searchsorted(stamps.normalize(), side="left")
    return [int(min(max(position, 0), len(bars) - 1)) for position in positions]


def prediction_markers(rows: list[dict], index: pd.DatetimeIndex, inside_bars: bool) -> list[dict]:
    """One marker per bar and direction: ``{position, direction, text, id}``.

    ``id`` is the newest prediction of the group; ``rows`` come newest first.
    """
    if not rows or not len(index):
        return []
    groups: dict[tuple[int, str], list[str]] = {}
    newest: dict[tuple[int, str], str] = {}
    for row, position in zip(rows, bar_positions([row["time"] for row in rows], index, inside_bars), strict=True):
        result = {True: "correct", False: "wrong"}.get(row["correct"], "open")
        newest.setdefault((position, row["direction"]), row["id"])
        groups.setdefault((position, row["direction"]), []).append(
            f"{row['horizon']} · {row['confidence']:.0%} · {result}"
        )
    markers = []
    for (position, direction), lines in groups.items():
        more = len(lines) - MAX_HOVER_LINES
        shown = lines[:MAX_HOVER_LINES] + ([f"and {more} more"] if more > 0 else [])
        markers.append({
            "position": position, "direction": direction, "id": newest[position, direction],
            "text": f"<b>Predicted {direction}</b><br>" + "<br>".join(shown) + "<br><i>Click for details</i>",
        })
    return markers
