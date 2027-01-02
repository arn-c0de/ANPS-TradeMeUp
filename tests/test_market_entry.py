"""Buying in steps below the high."""
from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.services.market_entry import MARKETS, STEPS, amount_due, measure_entry
from src.services.portfolio_advice import OrderRules


def entry(*prices, today=None):
    days = pd.bdate_range("2026-11-02", periods=len(prices))
    return measure_entry(pd.Series(prices, days, dtype=float), today or days[-1].date())


@pytest.mark.parametrize("prices, share, cheap, following", [
    ((100, 97), 0, False, 5),
    ((100, 95), 0.25, True, 10),
    ((100, 89, 93), 0.5, True, 20),     # a step stays reached
    ((100, 89, 97), 0.5, False, 20),    # but is not made up for at a high price
    ((100, 65), 1, True, None),
    ((100, 80, 101, 100), 0, False, 5),  # a new high starts again
])
def test_steps_count_from_the_latest_high(prices, share, cheap, following):
    found = entry(*prices)
    assert (found.share, found.cheap) == (share, cheap)
    assert (found.next_step.percent if found.next_step else None) == following


def test_old_or_missing_prices_give_no_steps():
    assert entry(100, 90, today=date(2027, 1, 20)) is None
    assert measure_entry(None, date(2027, 1, 2)) is None


@pytest.mark.parametrize("money, bought, due", [
    (1000, 0, 500), (500, 500, 0), (900, 100, 400), (200, 1000, 0), (1000, -300, 500), (0, 0, 0)])
def test_purchases_since_the_first_step_count(money, bought, due):
    assert amount_due(entry(100, 89), money, bought) == pytest.approx(due)


def test_nothing_is_due_after_a_recovery():
    assert amount_due(entry(100, 89, 98), 1000, 0) == 0


def test_the_portfolio_gets_an_amount(monkeypatch):
    from src.gui.tabs.portfolio import entry as tab

    def trade(kind, day, quantity):
        return SimpleNamespace(kind=kind, traded_on=day, quantity=quantity, price=10, currency="EUR", broker="A")
    portfolio = SimpleNamespace(
        cash=[],
        cash_value=lambda: 1000.0, fx=SimpleNamespace(rate=lambda currency, on: 1.0),
        transactions=[trade("buy", date(2026, 10, 1), 50), trade("buy", date(2026, 11, 4), 30),
                      trade("sell", date(2026, 11, 4), 10)])
    monkeypatch.setattr(tab, "load_portfolio", lambda base: portfolio)
    state = {}

    def show(*prices):
        days = pd.bdate_range("2026-11-02", periods=max(len(prices), 1))
        monkeypatch.setattr(tab, "load_closes", lambda symbol: pd.Series(prices, days, dtype=float) if prices else None)
        state.update(dict.fromkeys(MARKETS, entry(*prices) if prices else None))
    monkeypatch.setattr(tab, "load_entries", lambda today: state)
    show(100, 89)
    # Half of 1000 + 200, of which 200 is invested already
    assert "Invest €400.00" in str(tab.entry_plan(None, "EUR", None, None, OrderRules()))
    assert "Invest €300.00" in str(tab.entry_plan(None, "EUR", None, 200, OrderRules()))
    assert "Buy nothing now" in str(tab.entry_plan(None, "EUR", 250, None, OrderRules()))
    shown = str(tab.entry_plan("^GDAXI", "EUR", None, None, OrderRules()))
    assert "in a fund on the DAX" in shown and "not the best one to buy" in shown and "(reached)" in shown
    show(100, 98)
    assert "Prices are not low" in str(tab.entry_plan(None, "EUR", None, None, OrderRules()))
    show()
    assert "no current prices" in str(tab.entry_plan(None, "EUR", None, None, OrderRules()))


def test_the_check_buys_a_part_at_each_step():
    from scripts.evaluate_entry_rule import falls, value_after
    prices = np.array([100, 94, 88, 94, 101, 95, 110.0])
    assert falls(prices) == [(1, 100.0), (5, 101.0)]
    assert value_after(prices, 1, 100.0, (5, 10), None, 3) == pytest.approx((101 / 94 + 101 / 88) / 2)
    assert value_after(prices, 1, 100.0, (5, 20), None, 3) == pytest.approx((101 / 94 + 1) / 2)
    assert value_after(prices, 1, 100.0, (5, 20), 2, 3) == pytest.approx((101 / 94 + 101 / 94) / 2)


def test_fallen_markets_are_compared_with_those_near_their_high():
    from scripts.evaluate_entry_rule import compare_markets, count_reached
    days = pd.bdate_range("2026-01-01", periods=60)
    rising, falling = np.linspace(100, 200, 60), np.linspace(100, 50, 60)
    found = compare_markets(pd.DataFrame({"a": rising, "b": falling, "c": rising}, days), sessions=10, count=1)
    assert len(found) == 2 and (found.fallen < 0).all() and (found.near_high > 0).all()
    assert count_reached(np.array([100, 94, 88, 101, 70.0]), [(1, 100.0)]) == (1, 1, 0, 0)


def test_past_results_cover_every_step():
    for market in MARKETS.values():
        assert len(market.reached) == len(STEPS) and list(market.reached) == sorted(market.reached, reverse=True)
