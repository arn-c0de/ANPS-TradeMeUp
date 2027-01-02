"""The hit rate that stops suggestions is measured against a coin toss, so it needs two-sided calls."""

import uuid
from datetime import timedelta

import pytest

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.models.database import SessionLocal, utc_now
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.services.portfolio_advice import judged_from, load_hit_rate, signals_fail, waiting_time

UP = {"up": 0.5, "flat": 0.3, "down": 0.2}
DOWN = {"up": 0.2, "flat": 0.3, "down": 0.5}
FLAT = {"up": 0.3, "flat": 0.4, "down": 0.3}


@pytest.mark.requires_database
def test_undecided_predictions_do_not_block_working_signals():
    now = utc_now()
    with SessionLocal() as db:
        entity_id = f"T{uuid.uuid4().hex[:8].upper()}"
        db.add(Entity(entity_id=entity_id, entity_type="company", entity_name=entity_id))
        db.flush()

        def add(probabilities, right, wrong, model="test", horizon="5d"):
            for number in range(right + wrong):
                prediction = Prediction(
                    prediction_id=uuid.uuid4(), entity_id=entity_id, horizon=horizon, timestamp=now,
                    created_at=now - timedelta(days=number), model_version=model, direction_probabilities=probabilities, expected_return={"mean": 0.01},
                    confidence=0.6)
                db.add(prediction)
                db.flush()
                db.add(PredictionOutcome(
                    prediction_id=prediction.prediction_id, actual_return=1.0, horizon_return=1.0,
                    horizon_correct=number < right, horizon_resolved_at=now, evaluation_timestamp=now))
            db.flush()

        try:
            count, rate, _ = load_hit_rate(db)
            hits = count * (rate or 0.0)
            add(UP, 36, 24)
            add(DOWN, 30, 20, horizon="20d")
            add(FLAT, 34, 66)
            add(UP, 0, 10, model=ENSEMBLE_MODEL_VERSION)
            add(UP, 0, 10, horizon="1d")
            new_count, new_rate, always_up = load_hit_rate(db)
            added, right = new_count - count, new_count * new_rate - hits
            assert (added, right) == (110, pytest.approx(66))
            assert not signals_fail(added, right / added)
            assert 0 < always_up <= 1
            # Thirty articles on one report are one price move, right or wrong once
            for _ in range(30):
                add(UP, 0, 1)
            assert load_hit_rate(db).count == new_count
            for _ in range(30):
                add(DOWN, 0, 1)
            assert load_hit_rate(db).count == new_count + 1
        finally:
            db.rollback()


def test_without_enough_running_predictions_no_day_is_named():
    assert "new ones are needed" in waiting_time(None)


@pytest.mark.requires_database
def test_the_day_on_which_predictions_can_be_judged():
    now = utc_now()
    with SessionLocal() as db:
        entities = [f"T{uuid.uuid4().hex[:8].upper()}" for _ in range(200)]
        db.add_all([Entity(entity_id=entity, entity_type="company", entity_name=entity) for entity in entities])
        db.flush()

        def add(number, probabilities, horizon):
            # Two each: the second prediction of a day for a security is no new evidence
            db.add_all([Prediction(
                prediction_id=uuid.uuid4(), entity_id=entity, horizon=horizon, timestamp=now, created_at=now,
                model_version="test", direction_probabilities=probabilities, expected_return={"mean": 0.01},
                confidence=0.6) for entity in entities[:number] for _ in range(2)])
            db.flush()

        try:
            if judged_from(db, 0) is not None:
                pytest.skip("the database has running predictions of its own")
            add(200, FLAT, "5d")
            add(60, UP, "5d")
            assert judged_from(db, 30) is None
            early = judged_from(db, 40)
            add(60, DOWN, "20d")
            late = judged_from(db, 30)
            assert now.date() + timedelta(days=4) <= early < late <= now.date() + timedelta(days=35)
        finally:
            db.rollback()
