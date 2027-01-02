"""Predictions tab: key figures of everything that matches the filters."""
from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from src.gui.components import metric_card
from src.gui.utils.key_figures import NO_FIGURES, chance_of, counted, return_figure, share_figure
from src.models.predictions import Prediction, PredictionOutcome
from src.services.outcome_queries import followed_position

from .table import MAX_ROWS, filter_predictions


def load_prediction_figures(engine, **filters) -> dict:
    """Totals over all matching predictions, not only those the table shows."""
    position = followed_position()
    followed = PredictionOutcome.horizon_return * position
    stmt = select(
        func.count().label("total"), func.count(Prediction.entity_id.distinct()).label("companies"),
        func.count().filter(position == 1).label("up"), func.count().filter(position == -1).label("down"),
        func.avg(Prediction.confidence).label("confidence"),
        func.count().filter(Prediction.confidence > 0.7).label("sure"),
        func.count(PredictionOutcome.horizon_correct).label("judged"),
        func.coalesce(func.sum(cast(PredictionOutcome.horizon_correct, Integer)), 0).label("right"),
        func.avg(followed).label("result"), func.count(followed).label("results"),
    ).select_from(Prediction).outerjoin(
        PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
    with Session(engine) as db:
        return dict(db.execute(filter_predictions(stmt, **filters)).one()._mapping)


def prediction_figures(data: dict) -> list:
    total, up, down = data["total"], data["up"], data["down"]
    if not total:
        return NO_FIGURES  # the table says why it is empty
    right, right_tone, right_note = share_figure(
        data["right"], data["judged"], chance_of(data["judged"], data["results"]))
    result, result_tone = return_figure(data["result"], data["results"])
    return [
        metric_card("sparkles", "Predictions", f"{total:,}", meta_left=f"In {counted(data['companies'], 'symbol')}",
                    meta_right=f"Newest {MAX_ROWS} in the table" if total > MAX_ROWS else None),
        metric_card("trending-up", "Rising / falling", f"{up:,} / {down:,}", meta_left=f"{total - up - down:,} flat"),
        metric_card("shield-check", "Average confidence",
                    "\u2014" if data["confidence"] is None else f"{data['confidence']:.0%}",
                    meta_left=f"{data['sure']:,} above 70%"),
        metric_card("target", "Right direction", right, right_tone, meta_left=right_note,
                    meta_right=f"{total - data['judged']:,} still open" if total > data["judged"] else None),
        metric_card("coins", "Average result", result, result_tone,
                    meta_left=f"{counted(data['results'], 'ended call')} followed, before costs"),
    ]
