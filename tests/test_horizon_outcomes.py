"""Scoring of predictions at the end of their horizon."""

import uuid
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest
from sqlalchemy import select

from src.services import horizon_outcomes
from src.services.horizon_outcomes import forward_return, normalize_daily_bars

NOW = datetime(2026, 3, 31, tzinfo=UTC)


def bars(closes, start="2026-03-02", freq="B"):
    index = pd.date_range(start, periods=len(closes), freq=freq, tz="America/New_York")
    return pd.DataFrame({"Close": closes}, index=index)


def test_entry_is_the_next_close_that_can_be_traded():
    history = normalize_daily_bars(bars([100.0, 110.0, 99.0, 99.0]))
    during = forward_return(history, datetime(2026, 3, 2, 15, tzinfo=UTC), 1, NOW)
    after_close = forward_return(history, datetime(2026, 3, 2, 22, tzinfo=UTC), 1, NOW)
    assert during.fraction == pytest.approx(0.10)
    assert after_close.fraction == pytest.approx(-0.10)


def test_unfinished_bar_is_not_an_outcome():
    history = normalize_daily_bars(bars([100.0, 110.0]))
    as_of = datetime(2026, 3, 2, 15, tzinfo=UTC)
    assert forward_return(history, as_of, 1, datetime(2026, 3, 3, 18, tzinfo=UTC)) is None
    assert forward_return(history, as_of, 1, datetime(2026, 3, 4, 6, tzinfo=UTC)) is not None
    assert forward_return(history, as_of, 5, NOW) is None


def test_normalizing_leaves_the_cached_frame_alone():
    cached = bars([100.0, None, 101.0])
    assert len(normalize_daily_bars(cached)) == 2
    assert cached.index.tz is not None and len(cached) == 3
    assert normalize_daily_bars(None) is None


@pytest.mark.requires_database
def test_each_horizon_gets_its_own_frozen_return(monkeypatch):
    from src.models.database import SessionLocal
    from src.models.entities import Entity
    from src.models.predictions import Prediction, PredictionOutcome
    from src.services.outcome_queries import predictions_with_outcomes

    run = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    start = (now - timedelta(days=12)).replace(hour=0, minute=0, second=0, microsecond=0)
    history = pd.DataFrame({"Close": [100.0, 102.0, 101.0, 101.0, 101.0, 90.0] + [150.0] * 6},
                           index=pd.date_range(start, periods=12, freq="D"))
    frames = {run: history}
    monkeypatch.setattr(horizon_outcomes.market_data, "get_historical_data",
                        lambda ticker, **_: frames.get(ticker))
    with SessionLocal() as db:
        db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
        db.flush()
        ids = {}
        for horizon in ("1d", "5d", "20d"):
            row = Prediction(
                prediction_id=uuid.uuid4(), entity_id=run, timestamp=now, horizon=horizon,
                direction_probabilities={"up": 0.8, "down": 0.2}, expected_return={"mean": 0.01},
                confidence=0.5, model_version=run, created_at=start + timedelta(hours=10),
            )
            db.add(row)
            ids[horizon] = row.prediction_id
        db.flush()
        # 1d already has a live outcome, 5d has none
        db.add(PredictionOutcome(prediction_id=ids["1d"], actual_return=50.0,
                                 direction_correct=True, evaluation_timestamp=now))
        db.commit()
        try:
            horizon_outcomes.resolve_horizon_outcomes(db, max_tickers=None)
            frames[run] = history * 3 + 7  # later price changes must not matter
            horizon_outcomes.resolve_horizon_outcomes(db, max_tickers=None)

            found = {o.prediction_id: o for o in db.scalars(
                select(PredictionOutcome).where(PredictionOutcome.prediction_id.in_(ids.values())))}
            assert set(found) == {ids["1d"], ids["5d"]}
            one, five = found[ids["1d"]], found[ids["5d"]]
            assert (one.horizon_return, one.horizon_correct) == (pytest.approx(2.0), True)
            assert one.actual_return == 50.0
            assert (five.horizon_return, five.horizon_correct) == (pytest.approx(-10.0), False)
            assert one.horizon_resolved_at == start + timedelta(days=2)

            rows = predictions_with_outcomes(db, Prediction.model_version == run)
            assert sorted(r.actual_return for r in rows) == pytest.approx([-10.0, 2.0])
        finally:
            db.rollback()
            for model in (PredictionOutcome, Prediction):
                for item in db.scalars(select(model).where(model.prediction_id.in_(ids.values()))):
                    db.delete(item)
                db.flush()
            db.delete(db.get(Entity, run))
            db.commit()
