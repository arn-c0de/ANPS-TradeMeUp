"""How often predictions were right when an important event fell into their horizon.

An event counts for a prediction if it came after the prediction was made and before its
horizon ended. Only the 1 and 5 day predictions are used: 20 sessions nearly always hold a
rate decision and the inflation data, so there would be nothing to compare with.
"""
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.models.database import utc_now
from src.models.predictions import Prediction, PredictionOutcome
from src.services.event_calendar import horizon_end, market_event_times, past_known_from
from src.services.outcome_queries import followed_position
from src.services.portfolio_advice import MIN_SCORED, signals_fail
from src.utils.cache import cached_query

HORIZONS = ("1d", "5d")
DAYS = 180
REPORT, CALM = "Quarterly report", "None of these"
MIN_EVENTS = 3  # the predictions around one event share its outcome, so many of them are still one case
_TTL = 900


@dataclass(frozen=True)
class Score:
    """Predictions of a rise or fall around one kind of event."""
    count: int
    right: int
    rising: int  # right if all of them had said "rises"
    events: int = 0  # how many different ones; 0 for the predictions without any

    @property
    def rate(self) -> float | None:
        return self.right / self.count if self.count else None

    @property
    def always_up(self) -> float | None:
        return self.rising / self.count if self.count else None

    def judged(self, calm: bool = False) -> bool:
        return self.count >= MIN_SCORED and (calm or self.events >= MIN_EVENTS)

    @property
    def failing(self) -> bool:
        return signals_fail(self.count, self.rate, self.always_up)


def count_around(rows: Iterable, market: Mapping[str, Sequence[datetime]],
                 reports: Mapping[str, Sequence[datetime]]) -> dict[str, Score]:
    """Scores by kind of event.

    ``rows``: entity_id, created_at, horizon, correct, rising. ``market``: times by kind; ``reports``:
    times by company. A company without known reports counts for the market events only. All times are sorted.
    """
    sums: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    seen: dict[str, set] = defaultdict(set)
    for row in rows:
        end = horizon_end(row.created_at, row.horizon)
        hits = []
        for kind, times, owner in (*((kind, times, "") for kind, times in market.items()),
                                   (REPORT, reports.get(row.entity_id, ()), row.entity_id)):
            inside = times[bisect_right(times, row.created_at):bisect_right(times, end)]
            if inside:
                hits.append(kind)
                seen[kind].update((owner, at) for at in inside)
        if not hits and row.entity_id in reports:
            hits = [CALM]
        for kind in hits:
            sums[kind] = [a + b for a, b in zip(sums[kind], (1, row.correct, row.rising), strict=True)]
    return {kind: Score(*numbers, len(seen[kind])) for kind, numbers in sums.items()}


@cached_query(key_prefix="calendar:event_scores", ttl=_TTL)
def _read_scores(db_engine, reports: list[list]) -> dict[str, list[int]]:
    """``reports``: [symbol, ISO times]; part of the key of the cache, so it must not be the own holdings."""
    now = utc_now()
    since = max(now - timedelta(days=DAYS), past_known_from())
    market = market_event_times(since, now)
    statement = (
        select(Prediction.entity_id, Prediction.created_at, Prediction.horizon,
               PredictionOutcome.horizon_correct.label("correct"), (PredictionOutcome.horizon_return > 0).label("rising"))
        .join(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(Prediction.created_at >= since, Prediction.horizon.in_(HORIZONS),
               Prediction.model_version != ENSEMBLE_MODEL_VERSION, PredictionOutcome.horizon_correct.is_not(None),
               PredictionOutcome.horizon_return.is_not(None), followed_position().is_not(None))
    )
    times = {symbol: sorted(map(datetime.fromisoformat, texts)) for symbol, texts in reports}
    with Session(db_engine) as db:
        scores = count_around(db.execute(statement), market, times)
    return {kind: [score.count, score.right, score.rising, score.events] for kind, score in scores.items()}


def event_scores(db_engine, reports: Mapping[str, Iterable[datetime]]) -> dict[str, Score]:
    """Scores of the last months; ``reports``: times of the quarterly reports of companies in the news."""
    listed = [[symbol, [at.isoformat() for at in reports[symbol]]] for symbol in sorted(reports)]
    return {kind: Score(*numbers) for kind, numbers in _read_scores(db_engine, listed).items()}
