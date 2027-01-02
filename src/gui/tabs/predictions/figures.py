"""Predictions tab: key figures of everything that matches the filters."""
from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.gui.components import metric_card
from src.gui.utils.key_figures import NO_FIGURES, chance_of, counted, return_figure, share_figure
from src.models.predictions import Prediction, PredictionOutcome
from src.services.outcome_queries import followed_position

from .table import MAX_ROWS, filter_predictions


def load_prediction_figures(engine, **filters) -> dict:
    """Totals over all matching predictions, not only those the table shows."""
    position = followed_position()
    followed = PredictionOutcome.horizon_return * position
    # Ensembles repeat the predictions they are made of, so their results would count twice
    own = Prediction.model_version.is_distinct_from(ENSEMBLE_MODEL_VERSION)
    stmt = select(
        func.count().label("total"), func.count(Prediction.entity_id.distinct()).label("companies"),
        func.count().filter(position == 1).label("up"), func.count().filter(position == -1).label("down"),
        func.avg(Prediction.confidence).label("confidence"),
        func.count().filter(Prediction.confidence > 0.7).label("sure"),
        func.count().filter(PredictionOutcome.horizon_correct.is_(None)).label("open"),
        func.count(PredictionOutcome.horizon_correct).filter(own).label("judged"),
        func.coalesce(func.sum(cast(PredictionOutcome.horizon_correct, Integer)).filter(own), 0).label("right"),
        func.avg(followed).filter(own).label("result"), func.count(followed).filter(own).label("results"),
        func.avg(cast(PredictionOutcome.horizon_return > 0, Integer)).filter(own, position.is_not(None)).label("rising"),
    ).select_from(Prediction).outerjoin(
        PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
    with Session(engine) as db:
        return dict(db.execute(filter_predictions(stmt, **filters)).one()._mapping)


def prediction_figures(data: dict) -> list:
    total, up, down = data["total"], data["up"], data["down"]
    if not total:
        return NO_FIGURES  # the table says why it is empty
    right, right_tone, right_note = share_figure(
        data["right"], data["judged"], chance_of(data["judged"], data["results"], data.get("rising") and float(data["rising"])))
    result, result_tone = return_figure(data["result"], data["results"])
    return [
        metric_card("sparkles", "Predictions", f"{total:,}", meta_left=f"In {counted(data['companies'], 'symbol')}",
                    meta_right=f"Newest {MAX_ROWS} in the table" if total > MAX_ROWS else None),
        metric_card("trending-up", "Rising / falling", f"{up:,} / {down:,}", meta_left=f"{total - up - down:,} flat"),
        metric_card("shield-check", "Average confidence",
                    "\u2014" if data["confidence"] is None else f"{data['confidence']:.0%}",
                    meta_left=f"{data['sure']:,} above 70%"),
        metric_card("target", "Right direction", right, right_tone, meta_left=right_note,
                    meta_right=f"{data['open']:,} still open" if data["open"] else None),
        metric_card("coins", "Average result", result, result_tone,
                    meta_left=f"{counted(data['results'], 'ended call')} followed, before costs"),
    ]
