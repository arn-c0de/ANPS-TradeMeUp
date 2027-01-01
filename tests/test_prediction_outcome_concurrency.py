from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, select

from src.models.database import SessionLocal, engine, utc_now
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.services.prediction_performance_service import prediction_performance_service

pytestmark = pytest.mark.requires_database


def test_parallel_saves_create_one_outcome():
    entity_id = f"TEST-{uuid4().hex}"
    prediction_id = uuid4()
    waiting = [Event(), Event()]

    def save_outcome(index):
        with SessionLocal() as db:
            connection = db.connection()

            @event.listens_for(connection, "before_cursor_execute")
            def signal_write(_conn, _cursor, statement, _params, _context, _executemany):
                if "FOR UPDATE" in statement or statement.startswith("INSERT INTO prediction_outcomes"):
                    waiting[index].set()

            return prediction_performance_service.save_prediction_performance(
                prediction_id, {"total_return_pct": 1.0}, db,
            )

    try:
        with SessionLocal.begin() as db:
            db.add(Entity(entity_id=entity_id, entity_type="company", entity_name="Test"))
            db.add(Prediction(
                prediction_id=prediction_id,
                entity_id=entity_id,
                timestamp=utc_now(),
                horizon="1d",
                direction_probabilities={"up": 1},
                expected_return={"mean": 0.01},
                confidence=1.0,
                model_version="test",
            ))

        with ThreadPoolExecutor(max_workers=2) as executor:
            with engine.begin() as connection:
                connection.scalar(
                    select(Prediction.prediction_id)
                    .where(Prediction.prediction_id == prediction_id)
                    .with_for_update()
                )
                futures = [executor.submit(save_outcome, index) for index in range(2)]
                assert all(started.wait(timeout=5) for started in waiting)
            assert [future.result(timeout=5) for future in futures] == [True, True]

        with SessionLocal() as db:
            outcomes = db.scalars(
                select(PredictionOutcome).where(PredictionOutcome.prediction_id == prediction_id)
            ).all()
            assert len(outcomes) == 1
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(PredictionOutcome).where(PredictionOutcome.prediction_id == prediction_id))
            db.execute(delete(Prediction).where(Prediction.prediction_id == prediction_id))
            db.execute(delete(Entity).where(Entity.entity_id == entity_id))
