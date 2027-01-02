"""The price scale in the exit strategy of the prediction dialog."""
from types import SimpleNamespace

import pytest

from src.gui.helpers.prediction_details.simulation import (
    _build_exit_strategy_section,
    _price_scale,
    _scale_position,
)


@pytest.mark.parametrize("price, stop, target, expected", [
    (100, 90, 130, 25),   # rising: the target is above
    (100, 110, 70, 25),   # falling: the target is below
    (80, 90, 130, 0),     # beyond the stop loss
    (150, 90, 130, 100),  # beyond the take profit
    (None, 90, 130, None), (100, None, 130, None), (100, 90, None, None), (100, 90, 90, None),
])
def test_place_between_stop_loss_and_take_profit(price, stop, target, expected):
    assert _scale_position(price, stop, target) == expected


def test_scale_needs_an_entry_but_no_current_price():
    assert _price_scale(None, 100, 90, 130) is None
    loss, gain, now = _price_scale(100, None, 90, 130).children
    assert (loss.style["width"], gain.style["width"], now) == ("25.0%", "75.0%", None)
    assert _price_scale(100, 110, 90, 130).children[2].style["left"] == "50.0%"


def test_section_without_prices_or_target():
    simulation = SimpleNamespace(stop_loss_price=90.0, stop_loss_pct=None, stop_loss_type=None, take_profit_price=None,
                                 take_profit_pct=None, risk_reward_ratio=None, trailing_stop_price=None)
    assert "unknown" in str(_build_exit_strategy_section(simulation, None))
    assert _build_exit_strategy_section(None, None) is None
