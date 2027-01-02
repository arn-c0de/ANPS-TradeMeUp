"""Choice of the analysed models, and exports of rows with unusable numbers."""

import json
import random
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from src.agents import ab_testing_agent
from src.agents.ab_testing_agent import ABTestingAgent
from src.agents.model_performance_monitor import ModelPerformanceMonitor
from src.gui.tabs.databases import transfer
from src.models.database import SessionLocal
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.services.outcome_queries import recent_model_versions


@pytest.fixture
def outcome():
    """A stored prediction whose return is NaN, as written before unknown returns were refused."""
    entity_id, prediction_id = f"T{uuid.uuid4().hex[:8].upper()}", uuid.uuid4()
    with SessionLocal() as db:
        try:
            db.connection()
        except Exception:
            pytest.skip("PostgreSQL is not reachable")
        now = datetime.now(UTC)
        db.add(Entity(entity_id=entity_id, entity_type="company", entity_name="Test"))
        db.flush()
        db.add(Prediction(prediction_id=prediction_id, entity_id=entity_id, horizon="1d", timestamp=now,
                          created_at=now, direction_probabilities={"up": 1.0}, expected_return={"mean": 1.0},
                          confidence=0.5, model_version="test"))
        db.flush()
        row = PredictionOutcome(prediction_id=prediction_id, actual_return=float("nan"), error=float("nan"),
                                direction_correct=False, evaluation_timestamp=now, created_at=now)
        db.add(row)
        db.commit()
        try:
            yield row.outcome_id
        finally:
            for item in (row, db.get(Prediction, prediction_id), db.get(Entity, entity_id)):
                db.delete(item)
                db.flush()
            db.commit()


@pytest.mark.requires_database
def test_one_unusable_number_does_not_prevent_the_export(outcome, monkeypatch):
    monkeypatch.setattr(transfer, "_record_event", lambda *args, **kwargs: True)
    content, _ = transfer._export_db(["prediction_outcomes"])
    [row] = [row for row in json.loads(content)["data"]["prediction_outcomes"] if row["outcome_id"] == str(outcome)]
    assert row["actual_return"] is None


@pytest.mark.requires_database
def test_replacing_a_part_of_the_tables_deletes_nothing_and_says_why(outcome):
    result = transfer._execute_import({
        "format": transfer.EXPORT_FORMAT, "format_version": transfer.EXPORT_FORMAT_VERSION,
        "data": {"predictions": []}}, "replace")
    assert "depend on" in result["errors"][0]
    with SessionLocal() as db:
        assert db.get(PredictionOutcome, outcome) is not None


@pytest.mark.requires_database
def test_the_current_model_is_analysed_first(monkeypatch):
    entity_id = f"T{uuid.uuid4().hex[:8].upper()}"
    with SessionLocal() as db:
        db.add(Entity(entity_id=entity_id, entity_type="company", entity_name="Test"))
        db.flush()
        # Later than every stored prediction; rolled back at the end
        start = datetime.now(UTC) + timedelta(days=1)
        for age, model in enumerate(("m_current", "a_older", "z_oldest")):
            db.add(Prediction(entity_id=entity_id, horizon="1d", timestamp=start, created_at=start - timedelta(hours=age),
                              direction_probabilities={"up": 1.0}, expected_return={"mean": 1.0}, confidence=0.5,
                              model_version=model))
        db.flush()
        assert recent_model_versions(db, 2) == ["m_current", "a_older"]

        agent, compared = ABTestingAgent(db), []
        monkeypatch.setattr(agent, "analyze_ab_test", lambda *models: compared.append(models) or {})
        agent.process_batch(limit=3)
        assert compared == [("m_current", "a_older"), ("m_current", "z_oldest")]
        assert ModelPerformanceMonitor(db).process_batch(limit=1)["reports"][0]["model_version"] == "m_current"
        db.rollback()


def _outcome(day, actual_return, horizon="1d"):
    return SimpleNamespace(
        actual_return=actual_return, direction_probabilities={"up": 1.0}, expected_return={}, horizon=horizon,
        created_at=datetime(2026, 9, 1, tzinfo=UTC) + timedelta(days=day))


@pytest.mark.parametrize("hits_a, hits_b, winner", [(30, 10, "a"), (10, 30, "b"), (20, 21, None)])
def test_a_winner_needs_a_significant_difference(monkeypatch, hits_a, hits_b, winner):
    def rows(_db, *criteria):
        hits = hits_a if criteria[0].right.value == "a" else hits_b
        return [_outcome(index // 2, 1.0 if index < hits else -1.0) for index in range(40)]

    monkeypatch.setattr(ab_testing_agent, "predictions_with_outcomes", rows)
    result = ABTestingAgent(None).analyze_ab_test("a", "b")
    assert result["winner"] == winner
    assert result["improvement"] == pytest.approx((hits_b - hits_a) / 40)


def test_many_predictions_of_a_few_days_name_no_winner(monkeypatch):
    """All of a day follow the market of that day: 200 of them are still one observation."""
    monkeypatch.setattr(ab_testing_agent, "predictions_with_outcomes", lambda _db, *criteria: [
        _outcome(day, 1.0 if criteria[0].right.value == "a" else -1.0) for day in range(3) for _ in range(200)])
    result = ABTestingAgent(None).analyze_ab_test("a", "b")
    assert result["error"] == "insufficient_data" and "winner" not in result


@pytest.mark.parametrize("horizon, sessions", [("1d", 1), ("5d", 5)])
def test_equal_models_seldom_get_a_winner(monkeypatch, horizon, sessions):
    winners = 0
    for seed in range(200):
        rng = random.Random(seed)

        def rows(_db, *criteria, rng=rng):
            market = [rng.gauss(0, 1) for _ in range(80 + sessions)]
            return [_outcome(day, sum(market[day:day + sessions]) + rng.gauss(0, 0.5), horizon)
                    for day in range(80) for _ in range(10)]

        monkeypatch.setattr(ab_testing_agent, "predictions_with_outcomes", rows)
        winners += ABTestingAgent(None).analyze_ab_test("a", "b")["winner"] is not None
    assert winners <= 30  # about 5% for one session and 9% for five; one by one it was 40% and 70%


def test_models_are_compared_on_the_same_horizon(monkeypatch):
    def rows(_db, *criteria):
        days = [_outcome(day, 1.0 if day % 2 else -1.0) for day in range(30)]
        # More long predictions, all of them right, say nothing about the short ones
        return days + ([_outcome(day, 1.0, "20d") for day in range(30)] if criteria[0].right.value == "b" else [])

    monkeypatch.setattr(ab_testing_agent, "predictions_with_outcomes", rows)
    result = ABTestingAgent(None).analyze_ab_test("a", "b")
    assert (result["horizon"], result["improvement"], result["winner"]) == ("1d", 0.0, None)
