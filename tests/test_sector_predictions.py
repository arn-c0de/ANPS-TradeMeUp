"""Predictions for sectors, which have no price, are left out of scoring and simulation."""
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete

from scripts import backfill_prediction_performance as backfill
from src.models.database import SessionLocal
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.services.auto_prediction_processor import AutoPredictionProcessor
from src.services.market_data import market_data
from src.services.prediction_performance_service import PredictionPerformanceService
from src.simulations.trading_simulator import TradingSimulationEngine


@pytest.mark.requires_database
def test_sector_predictions_are_neither_scored_nor_simulated(monkeypatch):
    run = uuid.uuid4().hex[:8].upper()
    company, sector = f"{run}C", f"{run}S"
    seen = []

    def performance(self, prediction, entity, *_, **__):
        seen.append(entity.entity_id)

    monkeypatch.setattr(PredictionPerformanceService, "get_prediction_performance", performance)
    monkeypatch.setattr(market_data, "warm_up", lambda *_, **__: None)
    monkeypatch.setattr(TradingSimulationEngine, "_simulate_all",
                        lambda self, db, predictions: seen.extend(p.entity_id for p in predictions))
    monkeypatch.setattr(TradingSimulationEngine, "simulate_prediction",
                        lambda self, db, prediction, *_, **__: seen.append(prediction.entity_id))

    with SessionLocal() as db:
        db.add_all([Entity(entity_id=company, entity_type="company", entity_name="c"),
                    Entity(entity_id=sector, entity_type="sector", entity_name="s")])
        db.flush()
        now = datetime.now(UTC)
        db.add_all([Prediction(entity_id=e, timestamp=now, created_at=now, horizon="5d", model_version="t",
                               direction_probabilities={"up": 1.0}, expected_return={"mean": 0.01}, confidence=0.5)
                    for e in (company, sector)])
        db.commit()
    try:
        with SessionLocal() as db:
            for select_and_process in (
                lambda: backfill.backfill_prediction_outcomes(db),
                lambda: backfill.backfill_simulations(db),
                lambda: AutoPredictionProcessor().process_new_predictions(db),
                lambda: TradingSimulationEngine().process_batch(limit=10),
            ):
                seen.clear()
                select_and_process()
                assert company in seen
                assert sector not in seen
    finally:
        with SessionLocal() as db:
            db.execute(delete(Prediction).where(Prediction.entity_id.in_([company, sector])))
            db.execute(delete(Entity).where(Entity.entity_id.in_([company, sector])))
            db.commit()
