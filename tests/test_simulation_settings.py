"""Values in config/simulation_params.json must reach the simulation."""

import copy
import json
from pathlib import Path

import pytest

from src.simulations.risk_calculations import DEFAULT_WEIGHTS, configured_weights
from src.simulations.trading_simulator import TradingSimulationEngine

ROOT = Path(__file__).resolve().parents[1]
PARAMS = json.loads((ROOT / "config/simulation_params.json").read_text(encoding="utf-8"))


def _engine(tmp_path, change):
    params = copy.deepcopy(PARAMS)
    change(params)
    path = tmp_path / "params.json"
    path.write_text(json.dumps(params), encoding="utf-8")
    return TradingSimulationEngine(config_path=str(path))


def test_risk_weights_come_from_the_settings(tmp_path):
    """The file had them, but the code used its own copy."""
    engine = _engine(tmp_path, lambda params: params["risk_weights"].update(volatility_regime=0.9))
    assert engine.risk_calculator.weights["volatility_regime"] == 0.9
    assert TradingSimulationEngine().risk_calculator.weights == DEFAULT_WEIGHTS


@pytest.mark.parametrize("value", ["0.5", None, -1, True, float("nan"), float("inf")])
def test_unusable_weight_keeps_the_default(value):
    assert configured_weights({"risk_weights": {"market_impact": value, "description": "text"}}) == DEFAULT_WEIGHTS


def test_settings_without_weights():
    assert configured_weights({}) == DEFAULT_WEIGHTS


@pytest.mark.parametrize("regime, key", [("low", "normal"), ("high", "high_volatility"), ("stressed", "stressed")])
def test_slippage_follows_the_volatility(regime, key):
    _, costs = TradingSimulationEngine()._estimate_costs_bps(100.0, regime, "up", "5d", 10, 1e6)
    assert costs["slippage_bps"] == PARAMS["cost_parameters"]["slippage_bps"][key]


def test_launcher_does_not_print_the_database_password():
    source = (ROOT / "scripts/runtime/start_pipeline_optimized.sh").read_text(encoding="utf-8")
    printed = [line for line in source.splitlines() if line.strip().startswith(("echo", "printf"))]
    assert not [line for line in printed if "${DATABASE_URL" in line or "$DATABASE_URL" in line]
