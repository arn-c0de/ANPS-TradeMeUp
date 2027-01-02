"""Scoring of predictions at the end of their horizon."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.services import horizon_outcomes
from src.services.horizon_outcomes import forward_return, normalize_daily_bars
from src.simulations.risk_calculations import RiskCalculator, RiskInputs
from src.simulations.trading_simulator import TradingSimulationEngine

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


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
def test_bars_of_any_resolution_match_a_time_with_microseconds(unit):
    """yfinance delivers seconds; pandas 3 then refused every created_at."""
    frame = bars([100.0, 110.0, 99.0])
    frame.index = frame.index.as_unit(unit)
    as_of = datetime(2026, 3, 2, 15, 4, 5, 123456, tzinfo=UTC)
    assert forward_return(normalize_daily_bars(frame), as_of, 1, NOW).fraction == pytest.approx(0.10)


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
    from src.models.trading_simulation import TradingSimulation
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
        db.add(TradingSimulation(prediction_id=ids["5d"], entity_id=run, horizon="5d",
                                 decision="buy", expected_return_pct=1.0,
                                 actual_return_pct=0.1, divergence_pct=0.9))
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

            simulation = db.scalar(select(TradingSimulation).where(
                TradingSimulation.prediction_id == ids["5d"]))
            assert simulation.decision == "buy"
            assert simulation.actual_return_pct == pytest.approx(-10.0)
            assert simulation.divergence_pct == pytest.approx(11.0)

            rows = predictions_with_outcomes(db, Prediction.model_version == run)
            assert sorted(r.actual_return for r in rows) == pytest.approx([-10.0, 2.0])
        finally:
            db.rollback()
            for model in (TradingSimulation, PredictionOutcome, Prediction):
                for item in db.scalars(select(model).where(model.prediction_id.in_(ids.values()))):
                    db.delete(item)
                db.flush()
            db.delete(db.get(Entity, run))
            db.commit()


def simulate(actual_return_pct):
    """Simulate one trade with everything but the realised return held constant."""
    engine = TradingSimulationEngine()
    engine._find_simulation = lambda *_: None
    engine._get_latest_regime = lambda *_: None
    engine._get_market_snapshot = lambda *_: {
        "price": 100.0, "volume": 1_000_000, "timestamp": NOW}
    engine._resolve_actual_return = lambda *_: (None, actual_return_pct)
    engine.exit_calculator = SimpleNamespace(calculate_exit_levels=lambda **_: {})
    prediction = SimpleNamespace(
        prediction_id=uuid.uuid4(), entity_id="AAPL", horizon="1d", confidence=0.8,
        calibrated_confidence=None, direction_probabilities={"up": 0.8, "down": 0.2},
        expected_return={"mean": 0.03}, timestamp=NOW,
        created_at=datetime.now(UTC),  # still running, so it opens at the live price
    )
    db = SimpleNamespace(add=lambda _: None, flush=lambda: None)
    return engine.simulate_prediction(db, prediction, SimpleNamespace(entity_id="AAPL"))


def test_trade_decision_does_not_know_the_outcome():
    good, bad = simulate(3.0), simulate(-40.0)
    assert (good.actual_return_pct, bad.actual_return_pct) == (3.0, -40.0)
    for field in ("decision", "risk_score", "position_size_pct"):
        assert getattr(good, field) == getattr(bad, field)
    assert good.decision == "buy"


def test_simulation_prefers_the_return_over_the_horizon():
    engine = TradingSimulationEngine()
    engine.performance_service = None  # must not be asked for live prices
    db = SimpleNamespace(scalar=lambda _: SimpleNamespace(horizon_return=-3.0, actual_return=8.0))
    _, realised = engine._resolve_actual_return(
        db, SimpleNamespace(prediction_id=uuid.uuid4()), SimpleNamespace(entity_id="AAPL"))
    assert realised == -3.0


def test_popup_shows_the_result_after_the_horizon():
    from src.gui.helpers.prediction_details.performance import _build_horizon_result

    outcome = SimpleNamespace(horizon_return=-3.0, horizon_correct=False, horizon_resolved_at=NOW)
    assert "-3.00%" in str(_build_horizon_result(SimpleNamespace(horizon="5d", outcome=[outcome])))
    outcome.horizon_return = None
    for outcomes in ([outcome], []):
        assert "still open" in str(_build_horizon_result(SimpleNamespace(horizon="5d", outcome=outcomes)))


def test_finished_simulation_keeps_its_decision():
    engine = TradingSimulationEngine()
    engine._get_market_snapshot = None  # must not be simulated again
    existing = SimpleNamespace(decision="sell", expected_return_pct=-2.0, stop_loss_price=90.0,
                               actual_return_pct=0.1, divergence_pct=-2.1)
    prediction = SimpleNamespace(
        prediction_id=uuid.uuid4(), entity_id="AAPL", horizon="1d", confidence=0.8,
        calibrated_confidence=None, direction_probabilities={"up": 1.0},
        expected_return={"mean": 0.03},
    )
    db = SimpleNamespace(scalar=lambda _: SimpleNamespace(horizon_return=-3.0))
    result = engine.simulate_prediction(db, prediction, SimpleNamespace(entity_id="AAPL"), existing)
    assert result is existing
    assert (existing.decision, existing.stop_loss_price) == ("sell", 90.0)
    assert (existing.actual_return_pct, existing.divergence_pct) == (-3.0, 1.0)


def test_unknown_divergence_does_not_lower_the_risk():
    risky = {"model_uncertainty": 1.0, "volatility_regime": "stressed", "liquidity_stress": 1.0,
             "regime_confidence": 0.0, "transaction_cost_ratio": 1.0, "market_impact_bps": 50.0,
             "correlation_breakdown": 1.0, "position_size_pct": 10.0, "daily_volume_usd": 1.0}
    calculate = RiskCalculator().calculate
    unknown = calculate(RiskInputs(divergence_pct=None, **risky))["risk_score"]
    assert unknown > calculate(RiskInputs(divergence_pct=0.0, **risky))["risk_score"]
    assert unknown > 0.9


def test_holding_costs_include_the_weekend():
    engine = TradingSimulationEngine()
    one, five = (engine._calculate_overnight_costs("up", horizon) for horizon in ("1d", "5d"))
    assert five == pytest.approx(7 * one)


def test_costs_match_the_position_taken():
    # The 1 USD minimum commission on a 250 USD position, for buying and for selling it
    simulation = simulate(None)
    assert simulation.cost_breakdown["commission_bps"] == pytest.approx(80.0)
    position = simulation.simulation_metadata["position_info"]
    assert position["shares"] * 100.0 == pytest.approx(250.0)


@pytest.mark.requires_database
def test_dashboard_accuracy_per_horizon():
    from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
    from src.gui.tabs.dashboard.accuracy import create_horizon_accuracy, get_horizon_accuracy
    from src.models.database import engine
    from src.models.entities import Entity
    from src.models.predictions import Prediction, PredictionOutcome

    run = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    before = get_horizon_accuracy(engine).get("20d", {"total": 0, "correct": 0})
    ids = []
    with Session(engine) as db:
        try:
            db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
            db.flush()
            # Three rises, one fall; then one outside the 30 days, and an ensemble that repeats the first
            for realised, correct, age, model in (
                    (5.0, True, 1, run), (4.0, True, 1, run), (3.0, False, 1, run), (-3.0, False, 1, run),
                    (9.0, True, 60, run), (5.0, True, 1, ENSEMBLE_MODEL_VERSION)):
                prediction = Prediction(
                    prediction_id=uuid.uuid4(), entity_id=run, timestamp=now, horizon="20d",
                    direction_probabilities={"up": 1.0}, expected_return={"mean": 0.01},
                    confidence=0.5, model_version=model)
                db.add(prediction)
                db.flush()
                ids.append(prediction.prediction_id)
                db.add(PredictionOutcome(
                    prediction_id=prediction.prediction_id, horizon_return=realised,
                    horizon_correct=correct, evaluation_timestamp=now,
                    horizon_resolved_at=now - timedelta(days=age)))
            db.commit()
            entry = get_horizon_accuracy(engine)["20d"]
            assert entry["total"] - before["total"] == 4
            assert entry["correct"] - before["correct"] == 2
            if not before["total"]:
                assert entry["baseline"] == pytest.approx(0.75)
        finally:
            db.rollback()
            db.execute(delete(PredictionOutcome).where(PredictionOutcome.prediction_id.in_(ids)))
            db.execute(delete(Prediction).where(Prediction.entity_id == run))
            db.execute(delete(Entity).where(Entity.entity_id == run))
            db.commit()

    text = str(create_horizon_accuracy({"5d": {"total": 4, "correct": 2, "baseline": 0.75}}))
    assert "50%" in text and "Baseline 75%" in text and "too few to judge" in text
    assert text.count("No finished predictions") == 2
