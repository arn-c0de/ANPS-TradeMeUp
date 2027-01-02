"""Entity filters of the simulations tab: counts, date range and the unfiltered fallback."""
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete

from src.gui.tabs.simulations import options
from src.gui.utils.date_filter import in_date_range
from src.models.database import engine, get_scoped_session
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.trading_simulation import TradingSimulation


@pytest.fixture
def companies():
    used, unused = (f"T{uuid.uuid4().hex[:8].upper()}" for _ in range(2))
    now = datetime.now(UTC)
    with get_scoped_session() as db:
        db.add_all(Entity(entity_id=name, entity_type="company", entity_name=name) for name in (used, unused))
        db.flush()
        for created in (now, now - timedelta(days=10)):
            prediction = Prediction(entity_id=used, horizon="1d", timestamp=created, confidence=0.6,
                                    direction_probabilities={"up": 1.0}, expected_return={"mean": 1.0},
                                    model_version="test")
            db.add(prediction)
            db.flush()
            db.add(TradingSimulation(prediction_id=prediction.prediction_id, entity_id=used, horizon="1d",
                                     decision="hold", created_at=created))
    yield used, unused
    with get_scoped_session() as db:
        for model in (TradingSimulation, Prediction, Entity):
            db.execute(delete(model).where(model.entity_id.in_((used, unused))))


@pytest.mark.requires_database
def test_options_count_the_simulations_of_the_chosen_days(companies):
    used, unused = companies
    load = options.get_entity_options.__wrapped__

    def labels(date_range=None):
        return {option["value"]: option["label"] for option in load(engine, date_range)}

    assert labels()[used].endswith("- 2 Simulations")
    assert unused not in labels()
    today = date.today().isoformat()
    assert labels((today, None))[used].endswith("- 1 Simulation")
    assert used not in labels((None, (date.today() - timedelta(days=30)).isoformat()))


def test_unusable_dates_do_not_limit_the_range():
    class Statement:
        def where(self, *_):
            raise AssertionError("limited")

    statement = Statement()
    for date_range in (None, (None, None), ("no date", "")):
        assert in_date_range(statement, TradingSimulation.created_at, date_range) is statement
