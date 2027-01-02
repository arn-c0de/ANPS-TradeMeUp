"""Stop loss and take profit, checked against values worked out by hand."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from src.simulations.exit_strategy import ExitStrategyCalculator

PARAMS = json.loads((Path(__file__).resolve().parents[1] / "config/simulation_params.json").read_text(encoding="utf-8"))


def _exits(price=100.0, direction="up", method="atr_based", bars=20, day_range=2.0, **values):
    config = copy.deepcopy(PARAMS)
    config["stop_loss_take_profit"]["default_method"] = method
    history = pd.DataFrame({"High": [price + day_range / 2] * bars, "Low": [price - day_range / 2] * bars,
                            "Close": [price] * bars})
    provider = SimpleNamespace(get_historical_data=lambda *args, **kwargs: history)
    return ExitStrategyCalculator(config).calculate_exit_levels(**{
        "entry_price": price, "direction": direction, "volatility_regime": "medium", "risk_score": 0.5,
        "confidence": 0.5, "horizon": "5d", "market_data_provider": provider, "ticker": "TEST", **values})


@pytest.mark.parametrize("direction, stop, target", [("up", 96.0, 106.0), ("flat", 96.0, 106.0), ("down", 104.0, 94.0)])
def test_levels_follow_the_true_range(direction, stop, target):
    """A range of 2 a day, times 2 for the stop and 3 for the target."""
    exits = _exits(direction=direction)
    assert exits["method"] == "atr_based"
    assert (exits["stop_loss_price"], exits["take_profit_price"]) == pytest.approx((stop, target))
    assert exits["risk_reward_ratio"] == pytest.approx(1.5)


def test_stressed_markets_get_a_wider_stop():
    assert _exits(volatility_regime="stressed")["stop_loss_price"] == pytest.approx(94.0)


@pytest.mark.parametrize("bars, day_range", [(13, 2.0), (20, 0.0)])
def test_too_little_history_falls_back_to_the_risk(bars, day_range):
    exits = _exits(bars=bars, day_range=day_range)
    assert exits["method"] == "risk_adjusted"
    assert exits["stop_loss_pct"] == pytest.approx(2.5)  # 2% times (2.0 - 0.5 * 1.5)


def test_a_day_without_prices_is_left_out():
    bars = pd.DataFrame({"High": [101.0] * 20, "Low": [99.0] * 20, "Close": [100.0] * 20})
    bars.iloc[-1] = float("nan")
    assert ExitStrategyCalculator(PARAMS)._calculate_atr(bars) == pytest.approx(2.0)


def test_higher_risk_means_a_tighter_stop():
    stops = [_exits(method="risk_adjusted", risk_score=risk)["stop_loss_pct"] for risk in (0.0, 0.5, 1.0)]
    assert stops == pytest.approx([4.0, 2.5, 1.0])


@pytest.mark.parametrize("horizon, stop, target", [("1d", 1.5, 3.0), ("20d", 4.0, 8.0), ("other", 2.0, 4.0)])
def test_fixed_percentages_per_horizon(horizon, stop, target):
    exits = _exits(method="percentage_based", horizon=horizon)
    assert (exits["stop_loss_pct"], exits["take_profit_pct"]) == (stop, target)


@pytest.mark.parametrize("direction, stop", [("up", 0.475), ("down", 0.525)])
def test_penny_stock_keeps_a_least_distance(direction, stop):
    exits = _exits(price=0.5, direction=direction, method="percentage_based")
    assert exits["stop_loss_price"] == pytest.approx(stop)


def test_trailing_stop_starts_below_the_activation_price():
    assert _exits()["trailing_stop_price"] == pytest.approx(99.5)
    assert _exits(direction="down")["trailing_stop_price"] == pytest.approx(100.5)


@pytest.mark.parametrize("direction", ["up", "down"])
def test_no_level_is_ever_zero_or_negative(direction):
    exits = _exits(price=2.0, direction=direction, day_range=3.9)
    assert min(exits["stop_loss_price"], exits["take_profit_price"]) == pytest.approx(0.02)


@pytest.mark.parametrize("price, direction", [(2.0, "up"), (2.0, "down"), (0.5, "down")])
def test_stated_distances_match_the_levels(price, direction):
    """Also where a level below the entry was raised to stay above zero."""
    exits = _exits(price=price, direction=direction, day_range=price * 1.9)
    for name in ("stop_loss", "take_profit"):
        distance = abs(exits[f"{name}_price"] - price) / price * 100
        assert exits[f"{name}_pct"] == pytest.approx(distance)


@pytest.mark.parametrize("horizon, stop", [("1d", 98.21), ("5d", 96.0), ("20d", 92.0), ("other", 96.0)])
def test_the_distance_grows_with_the_root_of_the_time(horizon, stop):
    """Two daily ranges for 5 sessions; a month wanders twice as far, a day less than half."""
    exits = _exits(horizon=horizon)
    assert exits["stop_loss_price"] == pytest.approx(stop, abs=0.01)
    assert exits["risk_reward_ratio"] == pytest.approx(1.5)
    config = copy.deepcopy(PARAMS)
    config["stop_loss_take_profit"]["atr_based"]["scale_with_horizon"] = False
    history = pd.DataFrame({"High": [101.0] * 20, "Low": [99.0] * 20, "Close": [100.0] * 20})
    fixed = ExitStrategyCalculator(config)._calculate_atr_based_exits(
        100.0, "up", "medium", horizon, SimpleNamespace(get_historical_data=lambda *a, **k: history), "TEST")
    assert fixed["stop_loss_price"] == pytest.approx(96.0)
