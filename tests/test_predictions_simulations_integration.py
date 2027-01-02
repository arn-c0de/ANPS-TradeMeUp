"""A prediction with its simulation in the dialog and in the table of the Simulations tab."""
import uuid

import pytest
from sqlalchemy import delete

from src.gui.helpers.prediction_details import get_prediction_details
from src.gui.tabs.simulations.table import get_simulation_table
from src.models.database import SessionLocal, engine, utc_now
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.trading_simulation import TradingSimulation


@pytest.fixture
def simulated():
    """Id of a prediction that has a simulation, and its entity."""
    run = f"T{uuid.uuid4().hex[:8].upper()}"
    with SessionLocal() as db:
        db.add(Entity(entity_id=run, entity_type="company", entity_name=f"Company {run}"))
        db.flush()
        prediction = Prediction(
            entity_id=run, timestamp=utc_now(), horizon="5d", model_version="test", confidence=0.8,
            direction_probabilities={"up": 0.8, "flat": 0.1, "down": 0.1}, expected_return={"mean": 2.0})
        db.add(prediction)
        db.flush()
        prediction_id = prediction.prediction_id
        db.add(TradingSimulation(prediction_id=prediction_id, entity_id=run, horizon="5d", decision="buy",
                                 expected_return_pct=2.0, risk_score=0.2))
        db.commit()
    yield prediction_id, run
    with SessionLocal() as db:
        for model in (TradingSimulation, Prediction, Entity):
            db.execute(delete(model).where(model.entity_id == run))
        db.commit()


@pytest.mark.requires_database
def test_the_dialog_shows_the_simulation_of_a_prediction(simulated):
    prediction_id, run = simulated
    title, body, _ = get_prediction_details(engine, prediction_id)
    assert f"Company {run}" in str(title) and "UP prediction" in str(title)
    with_simulation = str(body)

    with SessionLocal() as db:
        db.execute(delete(TradingSimulation).where(TradingSimulation.entity_id == run))
        db.commit()
    _, body, _ = get_prediction_details(engine, prediction_id)
    assert "BUY" in with_simulation and "BUY" not in str(body)


@pytest.mark.requires_database
def test_an_unknown_prediction_is_reported():
    title, body, _ = get_prediction_details(engine, uuid.uuid4())
    assert title == "Error" and "Prediction not found" in str(body)


@pytest.mark.requires_database
def test_the_simulation_table_opens_the_dialog_of_its_prediction(simulated):
    prediction_id, run = simulated
    table = str(get_simulation_table(engine, entity_filter=[run]))
    assert str({"type": "sim-detail-btn", "index": str(prediction_id)}) in table
