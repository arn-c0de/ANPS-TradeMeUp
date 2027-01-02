"""A trained model must state probabilities that hold, and a chosen result must not be luck."""
import json

import numpy as np
import pandas as pd
import pytest

from src.agents.confidence_calibration_agent import ConfidenceCalibrationAgent
from src.services import backtest
from src.utils.prediction_math import temper


def test_a_temperature_changes_the_certainty_and_not_the_order():
    stated = [0.7, 0.2, 0.1]
    np.testing.assert_allclose(temper(stated, 1.0), stated)
    cooler, hotter = temper(stated, 0.5), temper(stated, 3.0)
    assert cooler[0] > 0.7 > hotter[0] > hotter[1] > hotter[2] > 0.1
    assert temper([[1.0, 0.0, 0.0], stated], 2.0).sum(axis=1) == pytest.approx([1.0, 1.0])


def test_overconfident_probabilities_get_a_temperature_above_one():
    from scripts.train_prediction_model import MIN_CALIBRATION_SAMPLES, fit_temperature

    rng = np.random.default_rng(3)
    labels = rng.integers(3, size=600)
    # Right in half of the cases, and 95% sure every time
    called = np.where(rng.random(600) < 0.5, labels, (labels + 1) % 3)
    stated = np.full((600, 3), 0.025)
    stated[np.arange(600), called] = 0.95
    temperature = fit_temperature(stated, labels)
    assert temper(stated, temperature).max(axis=1).mean() == pytest.approx(0.5, abs=0.05)
    few = MIN_CALIBRATION_SAMPLES - 1
    assert fit_temperature(stated[:few], labels[:few]) == 1.0


def _frame(samples, label):
    return pd.DataFrame({
        'timestamp': pd.date_range('2026-01-01', periods=samples, freq='D'),
        'x': [i % 2 for i in range(samples)],
        'target_direction': [label(i) for i in range(samples)],
    })


def test_a_model_is_judged_by_its_probabilities():
    pytest.importorskip('xgboost')
    from scripts.train_prediction_model import is_useful, train

    _, clear = train(_frame(400, lambda i: 'up' if i % 2 else 'down'), ['x'], min_samples=10, horizon=1)
    assert clear['log_loss'] < clear['prior_log_loss']
    assert clear['log_loss_lead'] > clear['log_loss_lead_error']
    assert is_useful(clear, 200)

    rng = np.random.default_rng(5)
    _, noise = train(_frame(400, lambda i: rng.choice(['up', 'flat', 'down'])), ['x'], min_samples=10, horizon=1)
    assert noise['temperature'] > 1  # it learned nothing, so it must not sound sure
    assert not is_useful(noise, 200)

    hits_only = {"train_samples": 160, "test_samples": 40, "accuracy": 0.5, "majority_baseline": 0.4}
    assert not is_useful({**hits_only, "log_loss_lead": 0.01, "log_loss_lead_error": 0.02}, 200)
    assert is_useful({**hits_only, "log_loss_lead": 0.05, "log_loss_lead_error": 0.02}, 200)


def test_samples_of_one_day_are_one_piece_of_evidence():
    from scripts.train_prediction_model import lead_over_prior

    # The model leans the same way all the time and the market decides per day whether that was right
    prior, labels = np.full(3, 1 / 3), np.repeat([0, 1, 0, 0], 10)
    stated = np.tile([0.5, 0.25, 0.25], (40, 1))
    each = pd.Series(pd.date_range('2026-01-01', periods=40, freq='D'))
    together = pd.Series(pd.date_range('2026-01-01', periods=4, freq='D').repeat(10))
    lead, error = lead_over_prior(stated, prior, labels, each)
    same_lead, wider = lead_over_prior(stated, prior, labels, together)
    assert lead == pytest.approx(same_lead)
    assert wider > error
    assert lead_over_prior(stated, prior, labels, together.iloc[[0] * 40])[1] == float('inf')


def test_the_agent_reads_the_temperature_of_its_model(tmp_path, monkeypatch):
    xgboost = pytest.importorskip('xgboost')
    from scripts.train_prediction_model import save_model
    from src.agents.prediction_agent import PredictionAgent
    from src.config.settings import settings
    from src.ml.feature_engineering import FeatureEngineer

    monkeypatch.setattr(settings, "model_path", str(tmp_path))
    monkeypatch.setattr(FeatureEngineer, "get_feature_names", staticmethod(lambda: ["a", "b"]))
    features = np.arange(12, dtype=float).reshape(6, 2)
    model = xgboost.XGBClassifier(n_estimators=20, n_jobs=1).fit(features, np.array([0, 0, 1, 1, 2, 2]))

    def predicted(temperature):
        save_model(model, "fixture_1d", temperature and {"temperature": temperature})
        agent = PredictionAgent("fixture")
        return agent, agent._predict_with_model({"a": 10.0, "b": 11.0}, FeatureEngineer, "1d")

    agent, plain = predicted(None)
    assert agent.temperatures == {"1d": 1.0, "5d": 1.0, "20d": 1.0}
    assert "trained_at" in json.loads((tmp_path / "fixture_1d.json").read_text())
    agent, tempered = predicted(4.0)
    assert agent.temperatures["1d"] == 4.0
    assert plain["source"] == tempered["source"] == "model"
    assert max(tempered["direction_probabilities"].values()) < max(plain["direction_probabilities"].values())
    assert abs(tempered["expected_return"]["mean"]) < abs(plain["expected_return"]["mean"])

    (tmp_path / "fixture_1d.json").write_text('{"temperature": "hot"}')
    assert PredictionAgent("fixture").temperatures["1d"] == 1.0
    (tmp_path / "fixture_1d.json").write_text('[broken')
    assert PredictionAgent("fixture").temperatures["1d"] == 1.0


def test_a_higher_confidence_is_never_calibrated_to_a_lower_one():
    agent = ConfidenceCalibrationAgent()
    # By chance the calls with 0.65 did better than those with 0.75
    scored = [(2, 0.65, hit) for hit in [1.0] * 24 + [0.0] * 16] + \
             [(3, 0.75, hit) for hit in [1.0] * 20 + [0.0] * 20] + \
             [(4, 0.85, hit) for hit in [1.0] * 36 + [0.0] * 4]
    calibration = agent._summarize_calibration(scored)
    assert [entry['avg_accuracy'] for entry in calibration['by_bin']] == pytest.approx([0.6, 0.5, 0.9])
    assert [entry['rising_accuracy'] for entry in calibration['by_bin']] == pytest.approx([0.55, 0.55, 0.9])
    low, middle, high = (agent.calibrate_confidence(c, calibration=calibration) for c in (0.69, 0.7, 0.85))
    assert low <= middle < high


def test_the_best_of_many_combinations_needs_more_than_a_single_result():
    rng = np.random.default_rng(11)
    days = {f"{day:03}": list(rng.normal(12, 60, 4)) for day in range(60)}
    low, high = backtest._interval(days, "1d")
    wide_low, wide_high = backtest._interval(days, "1d", tests=50)
    assert wide_low < low < high < wide_high
    assert (low + high) / 2 == pytest.approx((wide_low + wide_high) / 2, abs=3)


def test_the_scorecard_names_the_result_at_double_costs():
    from tests.test_backtest import sample

    crowd = [sample(day=n, realised=0.0015 if k else -0.01, entity=f"T{k}") for n in range(30) for k in range(4)]
    card = backtest.summarize(backtest.replay(crowd), cost_bps=10)["1d"]
    assert card["hit_rate"] == 0.75
    assert (card["mean_gain_bps"], card["mean_loss_bps"]) == (5.0, -110.0)
    assert card["net_bps"] == -23.8
    assert card["net_bps_double_costs"] == pytest.approx(card["net_bps"] - 10)
    assert card["brier_reference"] == pytest.approx(0.1875)


def test_many_articles_on_one_report_count_as_one_sample():
    pytest.importorskip('xgboost')
    from scripts.train_prediction_model import event_weights, fit

    # One report with 30 articles says "down", ten single ones say "up"
    frame = pd.DataFrame({
        'timestamp': [pd.Timestamp('2026-03-02 10:00', tz='UTC')] * 30
                     + list(pd.date_range('2026-03-03', periods=10, freq='D', tz='UTC')),
        'entity_id': ['AAA'] * 30 + [f'T{n}' for n in range(10)],
        'x': [1.0] * 40,
    })
    labels = pd.Series([0] * 30 + [2] * 10)
    weights = event_weights(frame)
    assert weights.sum() == pytest.approx(11)
    assert fit(frame[['x']], labels).predict(frame[['x']])[0] == 0
    assert fit(frame[['x']], labels, weights).predict(frame[['x']])[0] == 2
    assert event_weights(frame.drop(columns='entity_id')).eq(1.0).all()


def test_an_old_call_counts_less_in_the_ensemble():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from src.agents.meta_strategy_agent import MetaStrategyAgent

    now = datetime(2026, 6, 1, 12, tzinfo=UTC)

    def call(mean, up, hours):
        return SimpleNamespace(
            model_version="m", predicted_return=mean, confidence=max(up, 1 - up),
            direction_probabilities={"up": up, "flat": 0.0, "down": 1 - up},
            expected_return={"mean": mean, "p05": mean - 3, "p95": mean + 3, "is_percentage": True},
            created_at=now - timedelta(hours=hours))

    calls = [call(2.0, 0.7, 0), call(-2.0, 0.3, 14)]  # the second is one half-life old
    even, *_ = MetaStrategyAgent._aggregate(calls, {"m": 1.0})
    aged, _, probabilities = MetaStrategyAgent._aggregate(calls, {"m": 1.0}, now)
    assert even["mean"] == pytest.approx(0.0)
    assert aged["mean"] == pytest.approx(2.0 / 3)
    assert probabilities["up"] == pytest.approx((0.7 + 0.3 / 2) / 1.5)


def test_several_comparisons_share_the_chance_of_a_false_winner(monkeypatch):
    from src.agents import ab_testing_agent

    agent, levels = ab_testing_agent.ABTestingAgent(None), []
    assert agent.alpha == 0.05
    monkeypatch.setattr(ab_testing_agent, "recent_model_versions", lambda db, limit: ["new", "a", "b", "c", "d"])
    monkeypatch.setattr(agent, "analyze_ab_test", lambda *models: levels.append(agent.alpha) or {})
    agent.process_batch()
    assert levels == [pytest.approx(0.0125)] * 4
    assert not agent._test_significance([0.5, 0.6, 0.5, 0.6], [0.62, 0.72, 0.6, 0.7], agent.alpha)["significant"]
    assert agent._test_significance([0.5, 0.6, 0.5, 0.6], [0.62, 0.72, 0.6, 0.7], 0.05)["significant"]


def test_the_scorecard_tells_whether_the_stated_range_held():
    from tests.test_backtest import sample

    # Volatility of 2% a day: the range of a session is the forecast plus or minus 3.3%
    calm = [sample(day=n, realised=0.01, entity=f"T{k}") for n in range(10) for k in range(4)]
    wild = [sample(day=n, realised=0.08 if k else 0.01, entity=f"T{k}") for n in range(10) for k in range(4)]
    assert backtest.summarize(backtest.replay(calm))["1d"]["interval_coverage"] == 1.0
    assert backtest.summarize(backtest.replay(wild))["1d"]["interval_coverage"] == 0.25
    assert backtest.Trade("A", "2026-03-02", "1d", "other", 1, 0.0, 0.6, 0.01, 0.0, None, None).sigma == 0.0


def test_the_monitor_reports_how_often_the_range_held(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from src.agents.model_performance_monitor import ModelPerformanceMonitor

    predictions = [
        SimpleNamespace(direction_probabilities={"up": 1.0}, horizon="1d", actual_return=result,
                        expected_return={"mean": 0.5, "p05": -2.0, "p95": 3.0, "is_percentage": True},
                        created_at=datetime(2026, 1, 5 + day, tzinfo=UTC))
        for day, result in enumerate([1.0, -1.0, 2.5, 6.0, -4.0, 0.0])
    ] + [SimpleNamespace(direction_probabilities={"up": 1.0}, horizon="5d", actual_return=1.0, expected_return={},
                         created_at=datetime(2026, 1, 5, tzinfo=UTC))]
    monkeypatch.setattr("src.agents.model_performance_monitor.predictions_with_outcomes", lambda *_, **__: predictions)
    metrics = ModelPerformanceMonitor(MagicMock()).calculate_accuracy_metrics("m")
    assert metrics["interval_coverage"] == {"1d": pytest.approx(4 / 6)}
