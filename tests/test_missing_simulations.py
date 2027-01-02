"""Simulations that failed are made up for; the cache comes back once Redis does."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select

from src.models.database import SessionLocal
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.trading_simulation import TradingSimulation
from src.simulations import trading_simulator
from src.utils import cache


@pytest.mark.requires_database
def test_older_predictions_without_a_simulation_get_a_turn(monkeypatch):
    run = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    newest = [uuid.uuid4() for _ in range(12)]
    left_over = [uuid.uuid4() for _ in range(3)]
    too_old = uuid.uuid4()
    ages = {**{i: timedelta(minutes=n) for n, i in enumerate(newest)},
            **dict.fromkeys(left_over, timedelta(days=2)), too_old: timedelta(days=9)}
    with SessionLocal() as db:
        db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
        db.flush()
        db.add_all([Prediction(
            prediction_id=i, entity_id=run, timestamp=now - age, created_at=now - age, horizon="1d",
            direction_probabilities={"up": 1.0}, expected_return={}, confidence=0.5, model_version=run,
        ) for i, age in ages.items()])
        db.flush()
        db.add_all([TradingSimulation(prediction_id=i, entity_id=run, horizon="1d", decision="hold",
                                      expected_return_pct=1.0) for i in newest])
        db.commit()
    monkeypatch.setattr(trading_simulator, "priced_entity_ids",
                        lambda: select(Entity.entity_id).where(Entity.entity_id == run))
    engine = trading_simulator.TradingSimulationEngine()
    batches = []
    monkeypatch.setattr(engine, "_simulate_all",
                        lambda _db, predictions: batches.append([p.prediction_id for p in predictions]) or {})
    try:
        engine.process_batch(limit=10)
        engine.process_batch(limit=4)
    finally:
        with SessionLocal() as db:
            for model in (TradingSimulation, Prediction, Entity):
                db.execute(delete(model).where(model.entity_id == run))
            db.commit()
    full, small = batches
    assert set(left_over) <= set(full) and too_old not in full
    assert len(full) == len(set(full)) == 10
    assert full[3:] == newest[:7]
    # The newest keep half of the batch, however many others wait
    assert small[2:] == newest[:2]


def test_an_unreachable_redis_is_tried_again(monkeypatch):
    attempts = []

    class Cache:
        def __init__(self, enabled=True):
            attempts.append(enabled)
            self.failed_at = clock[0] if len(attempts) == 1 else None

    clock = [1000.0]
    monkeypatch.setattr(cache, "DatabaseCache", Cache)
    monkeypatch.setattr(cache, "_db_cache", None)
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    first = cache.get_db_cache()
    clock[0] += 30
    assert cache.get_db_cache() is first
    clock[0] += 40
    second = cache.get_db_cache()
    assert second is not first
    clock[0] += 500
    assert cache.get_db_cache() is second and len(attempts) == 2


def test_a_cache_that_is_switched_off_stays_off(monkeypatch):
    off = cache.DatabaseCache(enabled=False)
    monkeypatch.setattr(cache, "_db_cache", off)
    assert cache.get_db_cache() is off and off.failed_at is None
