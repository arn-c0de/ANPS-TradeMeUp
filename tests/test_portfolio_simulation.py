"""Replaying the suggestions for the portfolio on past prices."""
import random
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from src.services import portfolio_simulation as simulation
from src.services.portfolio_advice import Limits, OrderRules, Signal
from src.services.portfolio_simulation import Security, SimulationInputError, SimulationSettings
from src.services.portfolio_valuation import BENCHMARK, Holding

START, END = date(2026, 3, 2), date(2026, 3, 13)  # Monday to Friday of the next week
FREE = SimulationSettings(cost_pct=0.0, limits=Limits(1.0, 1.0, 1.0))


def security(symbol, prices=None, **columns):
    """Bars from ten weekdays before the start; ``prices`` are those since the start."""
    days = pd.bdate_range(end=END, periods=20)
    closes = [100.0] * 10 + list(prices or [100.0] * 10)
    bars = pd.DataFrame(dict.fromkeys(("Open", "High", "Low", "Close"), closes), index=days, dtype=float)
    for name, values in columns.items():
        bars.loc[bars.index[10:], name] = values
    return Security(symbol, symbol, "Technology", "EQUITY", 1e10, bars)


def holding(symbol, quantity=10.0):
    return Holding(symbol, symbol, ("A",), "Technology", "EQUITY", symbol, quantity, START, None)


def signal(symbol, score):
    return Signal(symbol, symbol, score, score * 10, 8.0, 3, None)


def run(settings, securities, signals=None, held=(), cash=0.0):
    return simulation.run(settings, START, END, cash, [(holding(s), q) for s, q in held],
                          {s.symbol: s for s in securities},
                          {pd.Timestamp(day): found for day, found in (signals or {}).items()}, None)


def test_without_signals_the_portfolio_only_follows_its_prices():
    history, account, _ = run(FREE, [security("ACME", [100 + n for n in range(10)])], held=[("ACME", 10)], cash=50)
    assert history["simulated"].tolist() == history["hold"].tolist()
    assert (history["simulated"].iloc[0], history["simulated"].iloc[-1]) == (1050, 1140)
    assert not account.trades


def test_orders_are_executed_at_the_opening_and_cost_fee_and_spread():
    settings = replace(FREE, cost_pct=1.0, rules=OrderRules(fee=2.0))
    history, account, _ = run(settings, [security("ACME", Open=110.0)],
                              {START: {"ACME": signal("ACME", 0.5)}}, cash=1000)
    trade = account.trades[0]
    assert (trade.day, trade.kind, trade.price) == (START, "buy", pytest.approx(111.1))
    assert trade.amount + trade.fee == pytest.approx(1000)  # never more than there is
    assert account.cash == pytest.approx(0)
    assert account.spread == pytest.approx(trade.quantity * 1.1)
    assert history["simulated"].iloc[-1] == pytest.approx(trade.quantity * 100)


def test_decisions_do_not_know_the_day_they_are_made_for():
    """The price jumps at the opening: the amount follows from the close before."""
    settings = replace(FREE, limits=Limits(0.5, 1.0, 1.0))
    _, account, _ = run(settings, [security("ACME", [200.0] * 10)], {START: {"ACME": signal("ACME", 0.5)}}, cash=1000)
    assert account.trades[0].amount == pytest.approx(500)
    assert account.trades[0].quantity == pytest.approx(2.5)


def test_the_size_of_a_company_is_the_one_of_the_simulated_day():
    """Today's value left out what has fallen since and bought what was too small then."""
    fell = replace(security("FELL", [100.0] * 9 + [10.0]), market_cap=2e8)  # two billion on the day
    rose = replace(security("ROSE", [100.0] * 9 + [1000.0]), market_cap=2e9)  # 200 million on the day
    signals = {START: {s: signal(s, 0.5) for s in ("FELL", "ROSE")}}
    _, account, _ = run(FREE, [fell, rose], signals, cash=1000)
    assert {trade.symbol for trade in account.trades if trade.kind == "buy"} == {"FELL"}
    assert security("ACME").market_cap_before(pd.Timestamp(START)) == 1e10


def test_bad_news_reduce_a_holding_unless_only_purchases_are_simulated():
    signals = {START: {"ACME": signal("ACME", -0.5)}}
    _, account, _ = run(FREE, [security("ACME")], signals, held=[("ACME", 10)])
    assert [(t.kind, t.quantity, t.reason) for t in account.trades] == [("sell", pytest.approx(2.5), "Bad news")]
    _, account, _ = run(replace(FREE, buy_only=True), [security("ACME")], signals, held=[("ACME", 10)])
    assert not account.trades


def test_sales_are_large_enough_for_their_fee():
    """Smallest order: 50. Slightly too much is kept, a small position with bad news goes at once."""
    limits = replace(FREE, limits=Limits(0.10, 1.0, 1.0))
    _, account, _ = run(limits, [security("ACME")], {START: {}}, held=[("ACME", 1.1)], cash=900)
    assert not account.trades
    _, account, _ = run(FREE, [security("ACME")], {START: {"ACME": signal("ACME", -0.5)}}, held=[("ACME", 0.4)])
    assert account.trades[0].quantity == pytest.approx(0.4)
    assert not account.lots


@pytest.mark.parametrize("closed_days, bought_on, dropped", [(1, [3], 0), (10, [], 1)])
def test_orders_wait_for_the_exchange_but_not_forever(closed_days, bought_on, dropped):
    closed = security("ACME")
    closed = replace(closed, bars=closed.bars.drop(pd.bdate_range(START, periods=closed_days)))
    _, account, not_traded = run(FREE, [closed], {START: {"ACME": signal("ACME", 0.5)}}, cash=1000)
    assert ([t.day.day for t in account.trades], not_traded) == (bought_on, dropped)


def test_monthly_payments_are_no_gain_and_do_not_hide_a_loss():
    days = pd.bdate_range("2026-02-16", "2026-04-02")
    falling = pd.Series([100.0 - n for n in range(len(days))], index=days)
    bars = pd.DataFrame(dict.fromkeys(("Open", "High", "Low", "Close"), falling))
    acme = Security("ACME", "ACME", "Technology", "EQUITY", 1e10, bars)
    history, account, _ = simulation.run(
        replace(FREE, monthly=1000), date(2026, 2, 23), date(2026, 4, 2), 0.0, [(holding("ACME"), 10.0)],
        {"ACME": acme}, {}, falling)
    assert history["paid"].iloc[[0, -1]].tolist() == [960, 2960]  # first of March and of April
    assert account.cash == 2000
    assert simulation.gain_pct(history) == pytest.approx((2000 + 10 * falling.iloc[-1]) / 2960 * 100 - 100)
    # All in the falling fund: it lost from its high as much as the fund itself
    assert simulation.drawdown_pct(history, "benchmark") == pytest.approx((falling.iloc[-1] / 96 - 1) * 100)


def test_alternatives_change_one_thing_and_leave_out_the_current_settings():
    others = simulation.alternatives(FREE)
    assert "Only buy" in others and "Decide every 4 weeks" in others
    assert not {"Buy and sell", "Decide every week", "No stop loss", "Without fee, spread and tax"} & set(others)
    weekly = set(simulation.decision_days(START, date(2026, 12, 31), 5))
    assert all(set(simulation.decision_days(START, date(2026, 12, 31), other.every)) <= weekly
               for other in others.values())


def test_prices_are_downloaded_once_and_failures_again(monkeypatch):
    asked = []

    def history(symbol, period):
        asked.append(symbol)
        return security(symbol).bars if symbol != "GONE" else None

    monkeypatch.setattr(simulation, "_price_cache", {})
    monkeypatch.setattr(simulation, "market_data", SimpleNamespace(
        warm_up=lambda symbols, period: None, get_historical_data=history,
        get_live_price=lambda symbol: {"price": 100.0, "currency": "EUR"}))
    reports = []
    for _ in range(2):
        found = simulation._load_securities(["ACME", "GONE"], "1y", SimpleNamespace(base="EUR"),
                                            lambda *counts: reports.append(counts))
        assert set(found) == {"ACME"}
    assert asked == ["ACME", "GONE", "GONE"]
    assert reports == [(0, 2), (1, 2)]


def test_the_capital_is_the_real_value_of_the_portfolio(monkeypatch):
    from src.gui.tabs import portfolio_simulation as tab

    held = [replace(holding("ACME"), value=1000.123), holding("GONE")]
    portfolio = SimpleNamespace(holdings=held, cash_value=lambda: 500.0, cash=[], transactions=[])
    monkeypatch.setattr(tab, "load_portfolio", lambda currency: portfolio)
    value, note = tab.own_capital("EUR")
    assert value == 1500.12 and "GONE" in note
    portfolio.holdings, portfolio.cash_value = [], lambda: 0.0
    assert tab.own_capital("EUR")[0] is None


def test_the_trades_are_exported():
    from src.gui.tabs.portfolio_simulation import trades_csv

    _, account, _ = run(FREE, [security("ACME")], {START: {"ACME": signal("ACME", 0.5)}}, cash=1000)
    lines = trades_csv(SimpleNamespace(trades=account.trades, names={"ACME": "=Acme, Inc."}, settings=FREE)).splitlines()
    assert lines[1] == '2026-03-02,ACME,"Text: =Acme, Inc.",buy,Good news,10.000000,100.0000,1000.00,0.00,,EUR'


def test_gains_by_security_add_up_to_the_result():
    settings = replace(FREE, cost_pct=1.0, rules=OrderRules(fee=2.0))
    history, account, _ = run(settings, [security("ACME", [100 + n for n in range(10)]), security("GLOBEX")],
                              {START: {"ACME": signal("ACME", 0.5), "GLOBEX": signal("GLOBEX", -0.5)}},
                              held=[("GLOBEX", 10)], cash=1000)
    gains = simulation.gains_by_security({"GLOBEX": 1000}, {
        "ACME": account.quantity("ACME") * 109, "GLOBEX": account.quantity("GLOBEX") * 100}, account.trades)
    assert list(gains) == ["ACME", "GLOBEX"]
    assert sum(gains.values()) == pytest.approx(history["simulated"].iloc[-1] - history["simulated"].iloc[0])


def test_shuffling_keeps_the_signals_and_changes_their_owner():
    names = [f"S{n}" for n in range(10)]
    daily = {name: signal(name, n / 10) for n, name in enumerate(names)}
    days = {pd.Timestamp(START): daily, pd.Timestamp(END): daily}
    dealt = simulation.shuffled(days, names, random.Random(1))
    first, second = dealt.values()
    assert first == second != daily
    assert sorted(s.score for s in first.values()) == sorted(s.score for s in daily.values())
    assert all(entity == s.entity_id == s.name for entity, s in first.items())


def test_past_holdings_are_counted_in_todays_shares():
    def trade(kind, quantity, day):
        return SimpleNamespace(transaction_id=None, symbol="ACME", broker="A", kind=kind, traded_on=day, fee=Decimal(0),
                               quantity=Decimal(quantity), price=Decimal(10), currency="EUR", created_at=day)

    asset = SimpleNamespace(name="Acme", asset_type="EQUITY", sector="Technology", prediction_ticker=None)
    portfolio = SimpleNamespace(assets={"ACME": asset}, transactions=[
        trade("buy", 5, date(2026, 1, 5)), trade("split", 4, date(2026, 3, 5)), trade("sell", 20, date(2026, 3, 6))])
    assert [(h.symbol, h.quantity) for h in simulation.holdings_on(portfolio, START)] == [("ACME", 20)]
    assert simulation.holdings_on(portfolio, date(2026, 1, 5)) == []


@pytest.mark.parametrize("opening, price", [(98.0, 90.0), (85.0, 85.0)])
def test_a_stop_loss_cannot_sell_above_the_opening(opening, price):
    prices = security("ACME", Open=[100.0, opening] + [80.0] * 8, Low=[95.0] + [80.0] * 9)
    _, account, _ = run(replace(FREE, stop_loss_pct=10, take_profit_pct=20), [prices], held=[("ACME", 10)])
    assert [(t.reason, t.price, t.day.day) for t in account.trades] == [("Stop loss", pytest.approx(price), 3)]
    assert account.cash == pytest.approx(10 * price)


def test_a_day_that_reaches_both_levels_counts_as_a_loss():
    prices = security("ACME", High=130.0, Low=70.0)
    _, account, _ = run(replace(FREE, stop_loss_pct=10, take_profit_pct=20), [prices], held=[("ACME", 10)])
    assert account.trades[0].reason == "Stop loss"


def test_taxes_are_refunded_by_losses_and_losses_last_into_the_next_year():
    account = simulation._Account(replace(FREE, tax_pct=25.0), 0.0)
    account._tax(2026, 100)
    assert account.cash == -25
    account._tax(2026, -140)
    assert (account.cash, account.taxes) == (0, 0)
    account._tax(2027, 50)
    assert account.taxes == pytest.approx(2.5)  # 50 less the 40 that were left


def test_the_oldest_shares_are_sold_first():
    account = simulation._Account(FREE, 300.0)
    account.buy(START, "ACME", 100, 10, "")
    account.buy(START, "ACME", 200, 20, "")
    account.sell(START, "ACME", 15, 30, "")
    assert account.trades[-1].gain == pytest.approx(10 * 20 + 5 * 10)
    assert account.quantity("ACME") == pytest.approx(5)


def test_signals_use_only_predictions_from_before_the_day():
    day = pd.Timestamp(START)
    midnight = day.to_pydatetime().replace(tzinfo=UTC)
    times = [midnight - timedelta(days=15), midnight - timedelta(hours=1), midnight, midnight + timedelta(hours=1)]
    predictions = [SimpleNamespace(
        entity_id=name, entity_name=name, horizon="20d", created_at=time, confidence=0.5, calibrated_confidence=None,
        direction_probabilities={"up": 0.6, "down": 0.2}, related_news_ids=None,
        expected_return={"mean": 1.0, "is_percentage": True},
    ) for name, time in zip(("OLD", "KNOWN", "NOW", "LATER"), times, strict=True)]
    assert set(simulation.signals_on(predictions, times, day)) == {"KNOWN"}


@pytest.fixture
def stored(monkeypatch):
    """A portfolio of 10 ACME and 500 in cash, and no predictions."""
    fx = SimpleNamespace(base="EUR")
    portfolio = SimpleNamespace(holdings=[holding("ACME"), holding("GONE")], cash_value=lambda: 500.0, cash=[], transactions=[], fx=fx)
    monkeypatch.setattr(simulation, "load_portfolio", lambda base: portfolio)
    monkeypatch.setattr(simulation, "load_past_predictions", lambda since: [])
    monkeypatch.setattr(simulation, "first_prediction_time", lambda: datetime(2026, 3, 1, 12, tzinfo=UTC))
    return portfolio


def prices(symbols, period, fx, report=None):
    return {s: security(s, [110.0] * 10) for s in symbols if s != "GONE"}


# ACME rises by 10% at once: 10 shares at 100 gain 100
@pytest.mark.parametrize("settings, value, gain", [
    (FREE, 1500, 100), (replace(FREE, amount=3000), 3000, 200), (replace(FREE, extra_cash=100), 1600, 100),
    (replace(FREE, amount=3000, own_portfolio=False), 3000, 0),
])
def test_the_total_amount_scales_the_portfolio(stored, settings, value, gain):
    result = simulation.simulate(settings, today=END, load_prices=prices)
    assert result.history.iloc[0].tolist() == pytest.approx([value] * 4)
    assert result.gain_pct("benchmark") == pytest.approx(10)
    assert result.gain_pct() == pytest.approx(gain / value * 100)
    assert result.missing == (["GONE"] if settings.own_portfolio else [])


def test_nothing_to_simulate_is_explained(stored, monkeypatch):
    with pytest.raises(SimulationInputError, match="amount"):
        simulation.simulate(SimulationSettings(own_portfolio=False), today=END, load_prices=prices)
    monkeypatch.setattr(simulation, "first_prediction_time", lambda: None)
    with pytest.raises(SimulationInputError, match="no predictions"):
        simulation.simulate(FREE, today=END, load_prices=prices)
    stored.holdings, stored.cash_value = [], lambda: 0.0
    with pytest.raises(SimulationInputError, match="empty"):
        simulation.simulate(replace(FREE, days=5), today=END, load_prices=prices)


def test_the_card_reads_its_inputs_and_shows_a_result(stored):
    from src.gui.tabs import portfolio_simulation as tab

    settings = tab.read_settings("portfolio", None, None, None, "EUR", "first", 5, "all", None, 30, 1,
                                 1, 0.1, 26.375, None, None, False)
    assert settings == SimulationSettings(rules=OrderRules(1), tax_pct=26.375)
    text = str(tab.render_result(simulation.simulate(settings, today=END, load_prices=prices)))
    assert "GONE" in text and "too few to tell" in text and BENCHMARK not in text
    card = str(tab.create_card())
    assert all(f"id='portfolio-sim-{name}'" in card for name in (*tab._INPUTS, "run", "result"))
