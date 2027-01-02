"""Steps that several views, pipeline phases or simulations share."""

from types import SimpleNamespace

import pytest

from scripts import run_mvp_pipeline as pipeline
from src.gui.tabs.news import _sentiment_badge, _state_badge, _weight
from src.gui.utils.decision_style import decision_color, risk_color
from src.gui.utils.strategy_style import evidence_mark
from src.simulations.trading_simulator import TradingSimulationEngine
from src.strategies.catalog import EVIDENCE


@pytest.mark.parametrize("score, color", [
    (None, "secondary"), (0.0, "success"), (0.4, "success"), (0.41, "warning"), (0.7, "warning"), (0.71, "danger"),
])
def test_risk_color(score, color):
    assert risk_color(score) == color


def test_decision_color():
    assert [decision_color(d) for d in ("buy", "sell", "hold", None)] == ["success", "danger", "secondary", "secondary"]


@pytest.mark.parametrize("score, color", [(0.31, "success"), (0.3, "secondary"), (-0.3, "secondary"), (-0.31, "danger")])
def test_sentiment_badge_limits(score, color):
    assert _sentiment_badge(SimpleNamespace(llm_metadata=None, sentiment={"overall": score})).color == color


def test_state_of_an_article_wins_over_its_impact():
    assert _state_badge("failed", None, 0.9).color == "warning"
    assert _state_badge("analyzed", None, None).children == "No Impact"
    strong, weak = _state_badge("analyzed", None, 0.4), _state_badge("analyzed", None, 0.39)
    assert (strong.color, weak.color) == ("warning", "secondary")
    assert strong.children[0].style == {"--share": "40%"} and strong.children[1] == "0.40"
    assert [_weight(impact) for impact in (None, 0.39, 0.4, 0.7)] == ["impact-low", "impact-low", "", "impact-high"]


def test_evidence_shows_as_many_steps_as_its_level():
    for evidence, level in (("none", 0), ("weak", 1), ("mixed", 2), ("supported", 3)):
        steps, text = evidence_mark(evidence).children
        assert [step.className for step in steps.children].count("on") == level and len(steps.children) == 3
        assert text == EVIDENCE[evidence]
    assert evidence_mark("weak", "Evidence").children[1] == "Evidence: weak"


def test_finished_trade_only_gets_its_result():
    trade = SimpleNamespace(decision="buy", expected_return_pct=2.0, stop_loss_price=5.0,
                            actual_return_pct=None, divergence_pct=None)
    TradingSimulationEngine._finish_simulation(trade, 1.5, 9.0)
    assert vars(trade) == {"decision": "buy", "expected_return_pct": 2.0, "stop_loss_price": 5.0,
                           "actual_return_pct": 1.5, "divergence_pct": 0.5}
    trade.expected_return_pct = None
    assert TradingSimulationEngine._finish_simulation(trade, 1.5, 9.0).divergence_pct == 9.0


class _Agent:
    """Stands in for every agent of the pipeline and notes its batches."""

    batches: list = []
    fails = False

    def __init__(self, *args):
        pass

    def process_batch(self, **batch):
        if self.fails:
            raise RuntimeError("batch failed")
        self.batches.append((type(self).__name__, batch))
        return {"processed": 1}

    def get_statistics(self):
        return {"total_articles": 1}


@pytest.fixture
def steps(monkeypatch):
    """Run the pipeline without agents, network and database."""
    done = []
    monkeypatch.setattr(_Agent, "batches", done)
    names = [name for name in vars(pipeline) if name.endswith("Agent")]
    for name in names:
        monkeypatch.setattr(pipeline, name, type(name, (_Agent,), {}))
    monkeypatch.setattr(pipeline, "activity_logger", SimpleNamespace(**{
        name: lambda *args: None for name in (
            "log_pipeline_start", "log_pipeline_complete", "log_phase", "log_activity",
            "log_agent_start", "log_agent_success", "log_agent_error")
    }))
    monkeypatch.setattr(pipeline, "verify_pipeline_lock", lambda work: done.append("lock"))
    monkeypatch.setattr(pipeline, "_collect_news", lambda db: {"total_articles": 1})
    monkeypatch.setattr(pipeline, "_detect_regime", lambda db: {"volatility": "low"})
    monkeypatch.setattr(pipeline, "_process_new_predictions", lambda db: done.append("new predictions"))
    return done


def test_pipeline_checks_the_lock_before_every_phase(steps):
    pipeline._run_pipeline(None, None)
    assert steps == [
        "lock", ("DataQualityAgent", {"limit": 50}),
        "lock", ("ContentUnderstandingAgent", {"limit": 3}),
        "lock", ("EntityMappingAgent", {"limit": 3}),
        "lock",
        "lock", ("SurpriseQuantificationAgent", {"limit": 10}),
        "lock", ("ImpactScoringAgent", {"limit": 5}),
        "lock", ("PredictionAgent", {"limit": 5}), "new predictions",
        "lock", ("TradingSimulationAgent", {"limit": 20, "lookback_days": 7}),
    ]


def test_pipeline_limit_and_failure(steps, monkeypatch):
    monkeypatch.setattr(pipeline.ImpactScoringAgent, "fails", True)
    with pytest.raises(RuntimeError, match="batch failed"):
        pipeline._run_pipeline(7, None)
    assert steps[-2:] == [("SurpriseQuantificationAgent", {"limit": 7}), "lock"]
