"""Predictions tab: how good the ended predictions were, by confidence and by company."""
from datetime import timedelta

import dash_bootstrap_components as dbc
from dash import html
from sqlalchemy import Integer, case, cast, func, select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.gui.utils.company_logos import company_label
from src.gui.utils.key_figures import chance_of, return_figure, share_figure
from src.models.database import utc_now
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.services.outcome_queries import followed_position
from src.utils.cache import cached_query

_TTL = 60
DAYS = 90
# Ended predictions a company needs to be listed, and companies per list
MIN_PER_COMPANY = 10
_LIST_LENGTH = 5

_BANDS = ("below 50%", "50 to 60%", "60 to 70%", "70% or more")


@cached_query(key_prefix="predictions:track_record", ttl=_TTL)
def load_track_record(engine, horizon: str, entities: list[str]) -> dict:
    """Results of the predictions that ended in the last days, whenever they were made."""
    market = PredictionOutcome.horizon_return
    position = followed_position()
    followed = market * position
    figures = (func.count(PredictionOutcome.horizon_correct), func.sum(cast(PredictionOutcome.horizon_correct, Integer)),
               func.avg(followed), func.count(followed),
               func.avg(cast(market > 0, Integer)).filter(position.is_not(None)))
    where = [Prediction.horizon == horizon, Prediction.model_version != ENSEMBLE_MODEL_VERSION,
             PredictionOutcome.horizon_correct.is_not(None),
             PredictionOutcome.horizon_resolved_at >= utc_now() - timedelta(days=DAYS)]
    if entities:
        where.append(Prediction.entity_id.in_(entities))
    band = case((Prediction.confidence < 0.5, 0), (Prediction.confidence < 0.6, 1),
                (Prediction.confidence < 0.7, 2), else_=3)

    def results(*columns):
        return select(*columns, *figures).select_from(Prediction).join(
            PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id).where(*where)

    def plain(judged, right, average, calls, rising):
        return [judged, int(right or 0), None if average is None else float(average), calls,
                None if rising is None else float(rising)]

    with Session(engine) as db:
        *total, market_average = db.execute(results().add_columns(
            func.avg(market).filter(position.is_not(None)))).one()
        bands = db.execute(results(band.label("band")).where(Prediction.confidence.is_not(None))
                           .group_by("band").order_by("band")).all()
        companies = db.execute(
            results(Entity.entity_id, Entity.entity_name).join(Entity, Entity.entity_id == Prediction.entity_id)
            .group_by(Entity.entity_id, Entity.entity_name).having(func.count() >= MIN_PER_COMPANY)
        ).all()
    ranked = sorted(([entity_id, name, *plain(*row)] for entity_id, name, *row in companies),
                    key=lambda row: (-row[3] / row[2], -row[2], row[0]))
    # With few companies each list gets one half, or the weak ones would stand among the best
    best = ranked[:min(_LIST_LENGTH, (len(ranked) + 1) // 2)]
    return {
        "total": plain(*total), "market": None if market_average is None else float(market_average),
        "bands": [[_BANDS[number], *plain(*row)] for number, *row in bands],
        "best": best, "worst": ranked[len(best):][-_LIST_LENGTH:][::-1],
    }


def _row(label, judged: int, right: int, average: float | None, calls: int,
         rising: float | None = None) -> html.Tr:
    share, share_tone, note = share_figure(right, judged, chance_of(judged, calls, rising))
    result, result_tone = return_figure(average, calls)
    return html.Tr([
        html.Td(label, className="cell-name"),
        html.Td(share, className=f"{share_tone} cell-number", title=note),
        html.Td(result, className=f"{result_tone} cell-number", title=f"{calls:,} calls followed, before costs"),
        html.Td(f"{judged:,}", className="text-muted cell-number"),
    ])


def _table(title: str, rows: list[html.Tr], hint: str | None = None) -> dbc.Col:
    return dbc.Col([
        dbc.Table([
            html.Thead(html.Tr([html.Th(title, title=hint), html.Th("Right", className="cell-number"),
                                html.Th("Result", className="cell-number"), html.Th("Ended", className="cell-number")])),
            html.Tbody(rows),
        ], size="sm", className="mb-0"),
    ], lg=4)


def track_record(data: dict) -> html.Div:
    judged = data["total"][0]
    if not judged:
        return html.Div(f"No prediction of this horizon ended in the last {DAYS} days.", className="text-muted small")

    def companies(rows):
        return [_row(company_label(entity_id, name), *row) for entity_id, name, *row in rows] or [html.Tr(html.Td(
            f"None with {MIN_PER_COMPANY} ended predictions", colSpan=4, className="text-muted small"))]

    rising = data["total"][4] if len(data["total"]) > 4 else None  # missing in an older cached answer
    return html.Div([
        dbc.Row([
            _table("By confidence", [
                *(_row(label, *row) for label, *row in data["bands"]),
                _row("All predictions", *data["total"]),
                html.Tr([html.Td("Always buying instead", className="cell-name"),
                         html.Td("" if rising is None else f"{rising:.0%}", className="cell-number"),
                         html.Td(return_figure(data["market"], data["total"][3])[0], className="cell-number"), html.Td()],
                        title="Average return of the same securities over the same days, for the calls that were followed"),
            ], "A useful confidence is right more often the higher it is"),
            _table("Most often right", companies(data["best"])),
            _table("Least often right", companies(data["worst"])),
        ], className="g-4"),
        html.Small(f"Predictions of this horizon that ended in the last {DAYS} days, before costs. Gray: fewer than 30.",
                   className="text-muted d-block mt-2"),
    ])
