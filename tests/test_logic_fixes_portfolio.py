"""Regression tests of logic errors in the suggestions for the portfolio and the Trade tab."""
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.gui.tabs.trade.data import open_day_trades
from src.services.portfolio_advice import (
    Candidate,
    Limits,
    Signal,
    advise,
    unbooked_money,
)

DAY = date(2026, 12, 30)
FX = SimpleNamespace(rate=lambda *_: 1.0)


def _trade(kind, quantity, price, hour, note=None):
    return SimpleNamespace(kind=kind, symbol="X", broker="A", quantity=Decimal(quantity), price=Decimal(price), fee=Decimal(0),
                           currency="EUR", traded_on=DAY, note=note, created_at=datetime(2026, 12, 30, hour, tzinfo=UTC))


def _plan(*trades, quantity, value):
    held = SimpleNamespace(symbol="X", name="X", quantity=quantity, value=value)
    return SimpleNamespace(holdings=[held], portfolio=SimpleNamespace(transactions=list(trades), fx=FX))


def test_what_was_bought_and_sold_today_is_not_bought_again():
    idea = Candidate("X", "Technology", False, Signal("X", "X", 0.5, 2.0, 8.0, 3, None), price=10.0)
    assert advise([], {}, [idea], 1000, Limits())[1]
    assert advise([], {}, [idea], 1000, Limits(), skip={"X"})[1] == {}


def test_a_day_trade_is_closed_even_if_the_sale_was_entered_first():
    plan = _plan(_trade("sell", 10, 11, 8), _trade("buy", 10, 10, 9, "Day trade"), _trade("buy", 5, 10, 10), quantity=5, value=50)
    assert open_day_trades(plan) == []


def test_a_split_changes_the_shares_of_a_day_trade():
    split = _trade("split", 2, 0, 12)
    split.traded_on = date(2026, 12, 31)
    [found] = open_day_trades(_plan(_trade("buy", 10, 10, 9, "Day trade"), split, quantity=20, value=100))
    assert found.quantity == 20 and found.gain_pct == pytest.approx(0)


def test_cash_entered_after_midnight_includes_the_trades_of_the_day_before(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    try:
        entered = SimpleNamespace(broker="A", updated_at=datetime(2026, 12, 30, 23, 30, tzinfo=UTC))  # the 31st in Berlin
        late = _trade("buy", 1, 100, 23)
        late.created_at = datetime(2026, 12, 31, 9, tzinfo=UTC)
        portfolio = SimpleNamespace(cash=[entered], transactions=[late], fx=FX)
        assert unbooked_money(portfolio) == 0
        late.traded_on = date(2026, 12, 31)
        assert unbooked_money(portfolio) == -100
    finally:
        monkeypatch.undo()
        time.tzset()
