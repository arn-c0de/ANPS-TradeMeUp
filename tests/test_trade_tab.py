"""Trade tab: what it suggests for the next session, and that money is given out only once."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.gui.tabs.portfolio.advice import _advice_reasons
from src.gui.tabs.trade import data, views
from src.gui.tabs.trade.reminder import reminder
from src.services import day_trading, portfolio_advice
from src.services.day_trading import (
    DayTrade,
    find_day_trades,
    last_close,
    size_day_trades,
    trading_session,
)
from src.services.portfolio_advice import HitRate, Limits, OrderRules, Signal
from src.services.portfolio_valuation import Holding

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)  # a Saturday
GOOD, BAD = (500, 0.60), (500, 0.45)


def signal(name, score, sigma=8.0, predictions=3):
    return Signal(name, name, score, 1.0, sigma, predictions, None)


def day_trade(score=0.3, move=2.0, price=100.0):
    return DayTrade(signal("X", score), score < 0, move, price, "USD", price)


@pytest.mark.parametrize("now, session", [
    (NOW, date(2027, 1, 4)),
    (datetime(2027, 1, 4, 13, tzinfo=UTC), date(2027, 1, 4)),   # before the open
    (datetime(2027, 1, 4, 20, tzinfo=UTC), date(2027, 1, 4)),   # open
    (datetime(2027, 1, 4, 22, tzinfo=UTC), date(2027, 1, 5)),   # closed
])
def test_the_session_is_the_running_or_next_one(now, session):
    assert trading_session(now) == session


def test_news_of_the_weekend_count_since_the_last_close():
    assert last_close(date(2027, 1, 4)) == datetime(2026, 12, 31, 21, tzinfo=UTC)


def test_the_stop_costs_no_more_than_the_risk():
    sized = size_day_trades([day_trade(move=10.0)], 10_000, 5_000, 0.005, Limits(), OrderRules())[0]
    assert sized.amount == pytest.approx(500) and sized.loss == pytest.approx(50)
    assert sized.stop == pytest.approx(90)
    assert day_trade(score=-0.3, move=10.0).stop == pytest.approx(110)


def test_day_trades_stay_within_the_limit_and_the_money():
    sized = size_day_trades([day_trade()] * 3, 10_000, 1_500, 0.005, Limits(), OrderRules(fee=1))
    assert [trade.amount for trade in sized] == pytest.approx([1000, 498, 0])
    last = size_day_trades([day_trade()], 10_000, 0, 0.005, Limits(), OrderRules(), 1_500)[0]
    assert (last.amount, last.instead) == (0, pytest.approx(1000))


def test_day_trades_need_a_price_and_a_clear_signal(monkeypatch):
    monkeypatch.setattr(day_trading, "market_data", SimpleNamespace(get_multiple_quotes=lambda symbols: {
        "UP": {"price": 10.0, "currency": "USD"}, "DOWN": {"price": 10.0, "currency": "USD"},
        "TINY": {"price": 1.0, "currency": "USD", "market_cap": 1e6}}))
    found = find_day_trades([signal("UP", 0.2), replace(signal("DOWN", -0.3), expected_return_pct=-1.0), signal("FLAT", 0.01), signal("NONE", 0.9),
                             signal("TINY", 0.9)], SimpleNamespace(rate=lambda currency: 0.5))
    assert [(trade.signal.entity_id, trade.short, trade.base_price) for trade in found] == [
        ("DOWN", True, 5.0), ("UP", False, 5.0)]


def test_strategies_are_combined_by_stock():
    rows = {"cross_sectional_momentum_12_1": {"buy": ["A", "B"], "short": []},
            "fifty_two_week_high_momentum": {"buy": ["A"], "short": ["B"]},
            "betting_against_beta": {"buy": ["C"], "short": []}}
    results = {"cross_sectional_momentum_12_1": {"alone": {"verdict": "better than the market"}},
               "betting_against_beta": {"alone": {"verdict": "worse than the market"}}}
    stocks, left_out = data.combine_strategies(rows, results, {"A": signal("A", 0.3)}, {"A": "Alpha"})
    assert [(stock.symbol, stock.action, len(stock.strategies), stock.news) for stock in stocks] == [
        ("A", "buy", 2, "buy"), ("B", "buy", 1, None)]
    assert stocks[0].proven == ("cross_sectional_momentum_12_1",) and stocks[1].against
    assert left_out == ["betting_against_beta"]


@pytest.fixture
def board(monkeypatch):
    trades, cash = [], []
    held = [Holding("DOWN", "Down", ("A",), "Energy", "EQUITY", "DOWN", 10.0, date(2026, 1, 5), 400.0, 40.0, "EUR", 400.0)]
    signals = {s.entity_id: s for s in (signal("DOWN", -0.3), signal("NEW", 0.4))}
    fx = SimpleNamespace(rate=lambda currency, day=None: 1.0)
    quotes = SimpleNamespace(get_multiple_quotes=lambda symbols: {
        s: {"price": 50.0, "currency": "EUR", "sector": "Healthcare", "asset_type": "EQUITY"} for s in symbols})
    monkeypatch.setattr(portfolio_advice, "load_portfolio", lambda base: SimpleNamespace(
        holdings=held, cash_value=lambda: 5000.0, fx=fx, transactions=trades, cash=cash))
    for module in (portfolio_advice, data):
        monkeypatch.setattr(module, "get_scoped_session", lambda: nullcontext())
    monkeypatch.setattr(portfolio_advice, "load_signals", lambda db: signals)
    monkeypatch.setattr(portfolio_advice, "market_data", quotes)
    monkeypatch.setattr(day_trading, "market_data", quotes)
    monkeypatch.setattr(data, "load_activity", lambda db: (9, NOW))
    monkeypatch.setattr(data, "judged_from", lambda db, count, *horizons: date(2027, 1, 18))
    monkeypatch.setattr(data, "load_evidence", lambda db, found: {})
    monkeypatch.setattr(data, "latest_signals", lambda: {
        "as_of": "2026-12-31", "trade_on": "2027-01-04", "stocks": 2,
        "rows": {"cross_sectional_momentum_12_1": {"buy": ["A"], "short": [], "held": 0}}})
    monkeypatch.setattr(data, "latest_results", lambda: {
        "cross_sectional_momentum_12_1": {"alone": {"verdict": "better than the market"}}})

    def build(hits=GOOD, day_hits=GOOD, due=0.0, mode="off", budget=None, needed=None):
        monkeypatch.setattr(portfolio_advice, "load_hit_rate", lambda db: hits)
        monkeypatch.setattr(data, "load_day_signals", lambda db, session: ({"DAY": signal("DAY", 0.5)}, HitRate(*day_hits)))
        monkeypatch.setattr(data, "steps_due", lambda *args: due)
        return data.load_board(NOW, "EUR", budget, Limits(), OrderRules(), mode, "^GSPC", needed, 0.005)
    build.trades, build.cash = trades, cash
    return build


def test_money_is_given_out_once(board):
    found = board(due=100_000)
    assert found.orders[0].action == "sell" and found.orders[0].amount == 100
    assert [order.source for order in found.orders if order.action == "buy"] == ["Good news, new", "Low prices"]
    spent = sum(order.amount for order in found.orders if order.action == "buy") + sum(t.amount for t in found.day_trades)
    assert spent + found.money_left == pytest.approx(5000)


def test_predictions_that_fail_give_no_amounts(board):
    found = board(hits=BAD, day_hits=BAD)
    assert not found.orders and found.money_left == 5000
    assert [trade.amount for trade in found.day_trades] == [0]
    text = str(views.day_view(found, "EUR")) + str(views.orders_view(found, "EUR"))
    assert "may rise" in text and "Nothing to buy or sell now" in text and "Watch list" in text


def test_too_few_judged_predictions_give_no_amounts(board):
    found = board(hits=HitRate(0, None), day_hits=(99, 0.9))
    assert not found.orders and found.money_left == 5000
    assert [trade.amount for trade in found.day_trades] == [0]
    text = str(views.day_view(found, "EUR")) + str(views.orders_view(found, "EUR"))
    assert "may rise" in text and "too few predictions have ended to judge them (0 of at least 100)" in text
    assert "predictions unproven" in str(views.figures(found, "EUR"))
    assert text.count("on Mon, 18 Jan 2027 at the earliest") == 2 and "Do not trade them yet" in text
    assert "no reason to trade yet" in text and "fits the signals" not in text
    # Low prices of the whole market do not depend on the predictions
    assert [order.source for order in board(hits=HitRate(0, None), due=1000).orders] == ["Low prices"]


def _trade(kind, entered, day=date(2027, 1, 2), broker="A"):
    return SimpleNamespace(kind=kind, symbol="NEW", broker=broker, quantity=Decimal(10), price=Decimal(50), fee=Decimal(1),
                           currency="EUR", traded_on=day, created_at=entered, note=None)


def test_recorded_trades_use_up_the_cash(board):
    balance = datetime(2027, 1, 2, 9, tzinfo=UTC)
    board.cash.append(SimpleNamespace(broker="A", updated_at=balance))
    later, before = balance + timedelta(hours=1), balance - timedelta(hours=1)
    board.trades += [_trade("buy", later), _trade("buy", later), _trade("sell", later),
                     _trade("buy", before), _trade("buy", later, date(2026, 5, 1)), _trade("buy", later, broker="B")]
    found = board()
    assert found.unbooked == pytest.approx(-501 - 501 + 499) and found.plan.cash == pytest.approx(5000 - 503)
    shown = str(views.orders_view(found, "EUR"))
    assert "Done today: 5 trades" in shown and "taken into account" in shown
    fixed = board(budget=1000)
    assert fixed.plan.budget == 1000 and "lower it" in str(views.orders_view(fixed, "EUR"))


def test_a_purchase_of_today_is_not_suggested_again(board, monkeypatch):
    held = board().plan.holdings[0]
    signals = {"DOWN": signal("DOWN", 0.4), "NEW": signal("NEW", 0.4)}
    monkeypatch.setattr(portfolio_advice, "load_signals", lambda db: signals)
    assert "DOWN" in {order.symbol for order in board().orders if order.action == "buy"}
    board.trades.append(_trade("buy", NOW))
    board.trades[0].symbol = held.symbol
    found = board()
    assert {order.symbol for order in found.orders if order.action == "buy"} == {"NEW"}
    item = next(item for item in found.plan.advice if item.holding.symbol == "DOWN")
    assert item.action == "hold" and "you bought it today" in _advice_reasons(item, found.plan)[0]
    board.trades[0].traded_on = date(2027, 1, 1)
    assert "DOWN" in {order.symbol for order in board().orders if order.action == "buy"}


def test_money_needed_soon_is_not_invested(board):
    found = board(due=100_000, needed=4_500)
    spent = sum(order.amount for order in found.orders if order.action == "buy") + sum(t.amount for t in found.day_trades)
    assert 0 < spent <= 500 and found.plan.capital == board().plan.capital
    assert not [order for order in board(due=100_000, needed=9_000).orders if order.action == "buy"]


def test_open_day_trades_are_listed_until_they_are_sold(board, monkeypatch):
    monkeypatch.setattr(data, "find_day_trades", lambda *args: [DayTrade(signal("DOWN", 0.5), False, 2.0, 40.0, "EUR", 40.0)])
    board.trades += [_trade("buy", NOW), _trade("sell", NOW + timedelta(hours=1))]
    for trade, quantity in zip(board.trades, (4, 1), strict=True):
        trade.symbol, trade.quantity = "DOWN", Decimal(quantity)
    assert not board().open_day_trades  # a purchase to keep
    board.trades[0].note = "day trade, small"
    found = board()
    item, = found.open_day_trades
    assert (item.quantity, item.price, item.gain_pct, item.session) == (3, 40, pytest.approx(-20), date(2027, 1, 4))
    assert (found.day_trades[0].amount, found.day_trades[0].instead) == (0, 0)
    shown = str(views.day_view(found, "EUR"))
    assert "'place': 'trade-open'" in shown and "'quantity': '3'" in shown and "Overdue" not in shown
    board.trades[0].traded_on = date(2026, 12, 30)
    assert "Overdue since Wed, 30 Dec" in str(views.day_view(board(), "EUR"))
    board.trades[1].quantity = Decimal(4)
    assert not board().open_day_trades


def test_the_dashboard_reminds_of_open_day_trades():
    def item(name, session):
        return data.OpenDayTrade(name, name, "A", 1.0, session, 10.0, 0.0)

    assert reminder([], NOW) is None
    due = reminder([item("Acme", date(2027, 1, 4))], NOW)
    assert due.color == "warning" and "Sell by Mon" in str(due) and "Acme" in str(due)
    both = reminder([item("Acme", date(2027, 1, 4)), item("Globex", date(2026, 12, 31))], NOW)
    assert both.color == "danger" and "Should have been sold already" in str(both) and "#trade" in str(both)


def test_a_day_trade_has_to_earn_its_costs():
    def sized(expected, fee=0.0, score=0.3):
        trade = replace(day_trade(score=score), signal=replace(signal("X", score), expected_return_pct=expected))
        return size_day_trades([trade], 10_000, 5_000, 0.005, Limits(), OrderRules(fee=fee))[0]

    assert sized(0.3).amount == pytest.approx(1000) and sized(0.1).amount == 0
    assert sized(0.3, fee=1).amount == 0  # the fees take another 0.2%
    assert sized(-0.5).amount == 0  # the forecast contradicts the direction
    assert sized(-0.5, score=-0.3).net_pct(OrderRules()) == pytest.approx(0.31)


def test_nothing_is_bought_of_what_is_to_be_sold(board, monkeypatch):
    monkeypatch.setattr(data, "latest_signals", lambda: {"as_of": "2026-12-31", "trade_on": "2027-01-04", "stocks": 1, "rows": {
        "cross_sectional_momentum_12_1": {"buy": ["DOWN"], "short": [], "held": 0}}})
    monkeypatch.setattr(data, "find_day_trades", lambda *args: [DayTrade(signal("DOWN", 0.5), False, 2.0, 40.0, "EUR", 40.0)])
    found = board()
    trade = found.day_trades[0]
    assert (trade.amount, trade.instead, found.stocks[0].most, found.proceeds) == (0, 0, 0, 100)
    assert "To be sold above" in str(views.day_view(found, "EUR"))
    assert "To be sold above" in str(views.strategies_view(found, "EUR", False, None))


def test_the_emergency_mode_pauses_purchases(board):
    found = board(mode="on")
    assert not [order for order in found.orders if order.action == "buy"]
    assert not any(trade.amount for trade in found.day_trades) and not any(stock.most for stock in found.stocks)
    assert "paused by the emergency mode" in str(views.day_view(found, "EUR"))


def test_only_proven_rules_give_an_amount(board, monkeypatch):
    assert board().stocks[0].most > 0
    monkeypatch.setattr(data, "latest_results", dict)
    assert board().stocks[0].most == 0


def test_old_signals_of_the_rules_are_not_shown(board, monkeypatch):
    monkeypatch.setattr(data, "latest_signals", lambda: {
        "as_of": "2026-12-29", "trade_on": "2026-12-30", "stocks": 2, "rows": {}})
    found = board()
    assert not found.fresh and "out of date" in str(views.strategies_view(found, "EUR", False, None))


def test_every_part_can_be_drawn(board):
    found = board(due=500)
    assert len(views.figures(found, "EUR")) == 5
    shown = str(views.orders_view(found, "EUR"))
    assert "'place': 'trade'" in shown and "Any fund on the S&P 500" in shown
    assert "at most" in str(views.strategies_view(found, "EUR", False, None))
    assert "Sell short" not in str(views.day_view(found, "EUR"))
    assert len(str(views.timetable(date(2027, 1, 4), True))) > len(str(views.timetable(date(2027, 1, 4), False)))
