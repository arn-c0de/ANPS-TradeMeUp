"""A failed download must not look like a calm market."""

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from src.agents import regime_detection_agent
from src.agents.impact_scoring_agent import ImpactScoringAgent
from src.agents.regime_detection_agent import RegimeDetectionAgent
from src.models.analysis import MarketRegime
from src.models.database import SessionLocal, utc_now
from src.services.market_regime import latest_regime
from src.simulations.trading_simulator import TradingSimulationEngine


@pytest.fixture
def db():
    """A session whose rows are never committed. Stored regimes stay, so the rows here are newer or far older."""
    with SessionLocal() as session:
        try:
            session.connection()
        except Exception:
            pytest.skip("PostgreSQL is not reachable")
        yield session
        session.rollback()


def _add(db, volatility, timestamp, metadata):
    row = MarketRegime(timestamp=timestamp, regime={"volatility": volatility}, regime_metadata=metadata)
    db.add(row)
    db.flush()
    return row


def test_placeholder_does_not_replace_the_measured_regime(db):
    now = utc_now()
    _add(db, "high", now - timedelta(microseconds=1), {"data_available": True})
    _add(db, "medium", now, {"data_available": False})
    assert latest_regime(db).regime == {"volatility": "high"}
    assert ImpactScoringAgent()._get_current_regime(db) == {"volatility": "high"}
    assert TradingSimulationEngine()._get_latest_regime(db).regime == {"volatility": "high"}


@pytest.mark.parametrize("metadata", [None, {}, {"vix_level": 30.0}])
def test_rows_from_before_the_mark_count_as_measured(db, metadata):
    _add(db, "high", utc_now(), metadata)
    assert latest_regime(db).regime == {"volatility": "high"}


def test_regime_is_known_for_a_week_and_not_before_its_time(db):
    measured = datetime(2001, 1, 10, tzinfo=UTC)
    _add(db, "high", measured, {"data_available": True})
    assert latest_regime(db, measured - timedelta(days=1)) is None
    assert latest_regime(db, measured + timedelta(days=6)).regime == {"volatility": "high"}
    assert latest_regime(db, measured + timedelta(days=8)) is None


def test_missing_vix_is_not_made_up(monkeypatch):
    prices = pd.DataFrame({"Close": [100.0 + day for day in range(260)]})
    monkeypatch.setattr(regime_detection_agent.market_data_provider, "get_historical_data",
                        lambda symbol, period: prices if symbol == "SPY" else None)
    assert RegimeDetectionAgent(None).detect_regime()["regime_metadata"]["data_available"] is False
