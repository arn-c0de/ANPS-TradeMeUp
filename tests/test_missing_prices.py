"""Gaps in the price data and failing rows must not spoil stored results."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import select

from src.models.database import SessionLocal
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.models.trading_simulation import TradingSimulation
from src.services.market_data import MarketDataProvider
from src.services.prediction_performance_service import PredictionPerformanceService, previous_close
from src.simulations.trading_simulator import TradingSimulationEngine

NAN = float("nan")


def _performance(closes, price=120.0):
    """Performance of an "up" call made three days ago; the last bar is from today."""
    now = datetime.now(UTC)
    days = pd.date_range(end=pd.Timestamp(now).normalize(), periods=len(closes), freq="D").as_unit("s")
    bars = pd.DataFrame({name: closes for name in ("Open", "High", "Low", "Close")}, index=days)
    service = PredictionPerformanceService()
    service.market_data = SimpleNamespace(get_live_price=lambda ticker: {"price": price},
                                          get_historical_data=lambda *args, **kwargs: bars)
    prediction = SimpleNamespace(prediction_id="x", created_at=now - timedelta(days=3),
                                 direction_probabilities={"up": 0.8}, expected_return={"mean": 1.0})
    return service.get_prediction_performance(prediction, SimpleNamespace(entity_id="AAA"))


def test_missing_close_on_the_entry_day_uses_the_close_before():
    """The return was NaN, and the prediction counted as wrong."""
    result = _performance([100.0, 100.0, NAN, 105.0, 106.0, 107.0])
    assert result["prediction_price"] == 100.0
    assert result["total_return_pct"] == pytest.approx(20.0)
    assert result["is_correct"] is True


def test_no_close_at_all_gives_no_result():
    assert _performance([100.0] * 6) is not None
    assert _performance([NAN] * 6) is None


@pytest.mark.parametrize("closes, expected", [
    ([100.0, 101.0, 102.0], 101.0), ([100.0, 101.0, NAN], 101.0), ([100.0, NAN, 102.0], 100.0), ([100.0], None)])
def test_previous_close_skips_gaps(closes, expected):
    assert previous_close(pd.DataFrame({"Close": closes})) == expected


def test_change_since_yesterday_while_today_has_no_close():
    assert _performance([100.0] * 5 + [NAN])["return_24h_pct"] == pytest.approx(20.0)


@pytest.mark.parametrize("value", [None, "n/a", NAN, float("inf")])
def test_unusable_quote_counts_as_no_price(value):
    assert MarketDataProvider._coerce_price(value) == 0.0


@pytest.fixture
def predictions():
    """Two stored predictions, removed again afterwards."""
    entity_id = f"T{uuid.uuid4().hex[:8].upper()}"
    ids = [uuid.uuid4(), uuid.uuid4()]
    with SessionLocal() as db:
        try:
            db.connection()
        except Exception:
            pytest.skip("PostgreSQL is not reachable")
        db.add(Entity(entity_id=entity_id, entity_type="company", entity_name="Test"))
        db.flush()
        now = datetime.now(UTC)
        for index, prediction_id in enumerate(ids):
            db.add(Prediction(prediction_id=prediction_id, entity_id=entity_id, horizon="1d", timestamp=now,
                              created_at=now - timedelta(seconds=index), direction_probabilities={"up": 1.0},
                              expected_return={"mean": 1.0}, confidence=0.5, model_version="test"))
        db.commit()
        try:
            yield db, ids
        finally:
            db.rollback()
            for model in (TradingSimulation, PredictionOutcome, Prediction):
                for row in db.scalars(select(model).where(model.prediction_id.in_(ids))):
                    db.delete(row)
                db.flush()
            db.delete(db.get(Entity, entity_id))
            db.commit()


@pytest.mark.parametrize("value", [None, NAN, float("inf")])
def test_unknown_return_is_not_saved(predictions, value):
    """As zero or NaN it would count as a wrong prediction and spoil every average."""
    db, ids = predictions
    assert PredictionPerformanceService().save_prediction_performance(ids[0], {"total_return_pct": value}, db) is False
    assert db.scalar(select(PredictionOutcome).where(PredictionOutcome.prediction_id == ids[0])) is None


def test_known_return_is_saved_and_updated(predictions):
    db, ids = predictions
    service = PredictionPerformanceService()
    for actual in (2.0, -1.0):
        assert service.save_prediction_performance(
            ids[0], {"total_return_pct": actual, "expected_return_pct": 1.0, "is_correct": actual > 0}, db)
    db.expire_all()
    [outcome] = db.scalars(select(PredictionOutcome).where(PredictionOutcome.prediction_id == ids[0]))
    assert (outcome.actual_return, outcome.error, outcome.direction_correct) == (-1.0, 2.0, False)


def test_one_row_the_database_refuses_does_not_stop_the_others(predictions, monkeypatch):
    db, ids = predictions
    engine = TradingSimulationEngine(market_data_provider=SimpleNamespace(warm_up=lambda *args, **kwargs: None))

    def simulate(db, prediction, entity, existing=None):
        simulation = TradingSimulation(
            prediction_id=prediction.prediction_id, entity_id=prediction.entity_id, horizon="1d",
            decision=None if prediction.prediction_id == ids[0] else "buy", confidence=0.5, expected_return_pct=1.0)
        db.add(simulation)
        return simulation

    monkeypatch.setattr(engine, "simulate_prediction", simulate)
    rows = [db.get(Prediction, prediction_id) for prediction_id in ids]
    stats = engine._simulate_all(db, rows)
    db.commit()
    assert (stats["errors"], stats["created"]) == (1, 1)
    assert db.scalars(select(TradingSimulation.prediction_id).where(
        TradingSimulation.prediction_id.in_(ids))).all() == [ids[1]]
