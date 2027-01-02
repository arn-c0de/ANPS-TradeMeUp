"""The user's portfolio: trades, gains, valuation and suggestions."""
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select

from scripts import evaluate_portfolio_signals as evaluation
from src.models.database import SessionLocal
from src.models.portfolio import PortfolioAsset, PortfolioCash, PortfolioTransaction
from src.services import portfolio_advice as advice
from src.services import portfolio_csv
from src.services import portfolio_valuation as valuation
from src.services.portfolio_advice import Candidate, Limits, Signal
from src.services.portfolio_ledger import (
    PortfolioInputError,
    complete_amounts,
    delete_transaction,
    replay,
    save_transaction,
    set_cash,
)
from src.services.portfolio_valuation import CurrencyConverter, Holding

DAY = date(2026, 3, 2)


def trade(kind, quantity, price, day=0, fee=0, symbol="ACME", broker="A", currency="EUR"):
    return SimpleNamespace(
        transaction_id=uuid.uuid4(), symbol=symbol, broker=broker, kind=kind,
        traded_on=DAY + timedelta(days=day), quantity=Decimal(str(quantity)),
        price=Decimal(str(price)), fee=Decimal(str(fee)), currency=currency,
        created_at=datetime(2026, 1, 1, tzinfo=UTC))


def holding(symbol, value, sector="Technology", asset_type="EQUITY", broker="A", cost=None):
    return Holding(symbol, symbol, (broker,), sector, asset_type, symbol, 1.0, DAY,
                   value if cost is None else cost, value, "EUR", value, 0.0)


def signal(symbol, score, sigma=8.0, predictions=3):
    return Signal(symbol, symbol, score, score * 10, sigma, predictions, None)


@pytest.mark.parametrize("given, expected", [
    ((2, 50, None), ("2", "50")),
    ((None, "80", "100"), ("1.25", "80")),   # a savings plan buys fractions
    ((4, None, 100), ("4", "25")),
    ((3, 33.33, 100), ("3", "33.33")),       # rounded by the broker
])
def test_two_of_quantity_price_and_amount_are_enough(given, expected):
    assert complete_amounts(*given) == tuple(Decimal(value) for value in expected)


@pytest.mark.parametrize("given", [
    (2, None, None), (None, None, 100), (0, 5, None), (None, 0, 5), (-1, 5, None),
    (2, 50, 200), ("nan", 5, None), ("x", 5, None),
])
def test_incomplete_or_contradicting_amounts_are_rejected(given):
    with pytest.raises(PortfolioInputError):
        complete_amounts(*given)


def test_sales_consume_the_oldest_shares_of_their_broker():
    ledger = replay([
        trade("buy", 10, 10, fee=5), trade("buy", 10, 20, day=1), trade("buy", 5, 99, broker="B"),
        trade("sell", 12, 30, day=2, fee=6),
    ])
    sale, = ledger.sales
    assert [(lot.quantity, lot.unit_cost) for lot in sale.lots] == [(10, Decimal("10.5")), (2, 20)]
    assert sale.proceeds == 354
    assert CurrencyConverter("EUR").cost(sale.lots) == 145
    assert [lot.quantity for lot in ledger.open_lots["ACME", "A"]] == [8]
    assert [lot.quantity for lot in ledger.open_lots["ACME", "B"]] == [5]


def test_fractions_can_be_sold_without_a_remainder():
    ledger = replay([trade("buy", "0.1", 1), trade("buy", "0.2", 1), trade("sell", "0.3", 1)])
    assert ledger.open_lots == {}


@pytest.mark.parametrize("trades", [
    [trade("buy", 1, 1), trade("sell", 2, 1, day=1)],
    [trade("buy", 5, 1, day=3), trade("sell", 1, 1)],               # sold before it was bought
    [trade("buy", 5, 1, broker="B"), trade("sell", 1, 1, day=1)],   # held elsewhere
])
def test_more_than_held_cannot_be_sold(trades):
    with pytest.raises(PortfolioInputError):
        replay(trades)


def test_prices_in_pence_and_missing_quotes():
    assert valuation.quote_price({"price": 250.0, "currency": "GBp"}) == (2.5, "GBP")
    assert valuation.quote_price({"price": 250.0, "currency": "USD"}) == (250.0, "USD")
    assert valuation.quote_price({"price": 0.0, "currency": "USD"}) is None
    assert valuation.quote_price(None) is None


def test_costs_use_the_exchange_rate_of_the_purchase_day(monkeypatch):
    days = pd.to_datetime(["2026-03-02", "2026-03-06"]).tz_localize("Europe/London")
    monkeypatch.setattr(valuation.market_data, "get_historical_data",
                        lambda *_, **__: pd.DataFrame({"Close": [0.8, 0.9]}, index=days))
    monkeypatch.setattr(valuation.market_data, "get_live_price", lambda _: {"price": 1.0})
    fx = CurrencyConverter("EUR")
    lots = replay([trade("buy", 10, 10, currency="USD")]).open_lots["ACME", "A"]
    assert fx.cost(lots) == pytest.approx(80)
    assert fx.rate("USD", date(2026, 3, 8)) == 0.9  # Sunday: the last known rate
    assert fx.rate("USD") == 1.0
    assert fx.rate("EUR", DAY) == 1.0


def test_brokers_are_combined_per_security():
    parts = [holding("X", 100, cost=50), holding("X", 300, broker="B", cost=350), holding("Y", 10)]
    first, second = valuation.combine_brokers(parts)
    assert (first.brokers, first.value, first.cost, first.gain, first.quantity) == (("A", "B"), 400, 400, 0, 2)
    assert second.symbol == "Y"


def test_an_unknown_part_makes_the_combined_value_unknown():
    unpriced = Holding("X", "X", ("B",), "Technology", "EQUITY", "X", 1.0, DAY, 10.0)
    combined, = valuation.combine_brokers([holding("X", 100), unpriced])
    assert combined.value is None
    assert combined.gain is None


def test_history_follows_trades_and_prices(monkeypatch):
    today = date.today()
    days = pd.date_range(today - timedelta(days=3), today)
    monkeypatch.setattr(valuation.market_data, "warm_up", lambda *_, **__: None)
    monkeypatch.setattr(valuation.market_data, "get_historical_data",
                        lambda *_, **__: pd.DataFrame({"Close": [10.0, 11, 12, 13]}, index=days))
    monkeypatch.setattr(valuation.market_data, "get_live_price",
                        lambda _: {"price": 13.0, "currency": "EUR"})
    offset = (today - DAY).days
    trades = [trade("buy", 2, 10, day=offset - 3), trade("sell", 1, 12, day=offset - 1)]
    portfolio = valuation.Portfolio("EUR", [], replay(trades), trades, {}, CurrencyConverter("EUR"))
    frame, missing = valuation.value_history(portfolio)
    assert list(frame["value"]) == [20, 22, 12, 13]
    assert list(frame["cost"]) == [20, 20, 10, 10]
    assert missing == []
    assert valuation.value_history(portfolio, brokers={"other"})[0].empty


def test_budget_respects_limits_and_is_never_exceeded():
    candidates = [Candidate(name, sector, False, signal(name, score)) for name, sector, score in (
        ("A", "Technology", 0.5), ("B", "Technology", 0.4), ("C", "Energy", 0.2))]
    orders = advice.allocate(5000, candidates, 10_000, {"Technology": 2_500}, Limits(0.10, 0.30))
    assert sum(orders.values()) <= 5000
    assert all(50 <= amount <= 1000 for amount in orders.values())
    assert orders.get("A", 0) + orders.get("B", 0) <= 500
    assert orders["C"] == 1000


def test_a_small_budget_goes_to_the_best_candidates():
    candidates = [Candidate(str(i), f"S{i}", False, signal(str(i), 0.1 + i / 100)) for i in range(10)]
    orders = advice.allocate(120, candidates, 10_000, {}, Limits())
    assert set(orders) == {"9", "8"}
    assert sum(orders.values()) == pytest.approx(120)
    assert advice.allocate(20, candidates, 10_000, {}, Limits()) == {}


def test_actions_for_holdings():
    holdings = [
        holding("UP", 500), holding("DOWN", 400, "Energy"), holding("BIG", 6000, "Utilities"),
        holding("ETF", 3000, "Funds", "ETF"), holding("QUIET", 100, "Healthcare"),
    ]
    signals = {"UP": signal("UP", 0.3), "DOWN": signal("DOWN", -0.3), "BIG": signal("BIG", 0.5)}
    result, _ = advice.advise(holdings, signals, [], 1000, Limits())
    actions = {item.holding.symbol: (item.action, round(item.amount)) for item in result}
    assert actions == {
        "UP": ("buy", 600), "DOWN": ("reduce", 100), "BIG": ("overweight", 4900),
        "ETF": ("hold", 0), "QUIET": ("hold", 0),
    }


def test_ideas_exclude_holdings_and_single_articles():
    signals = {s.entity_id: s for s in (
        signal("HELD", 0.5), signal("ONCE", 0.5, predictions=1), signal("WEAK", 0.05), signal("NEW", 0.3))}
    assert [s.entity_id for s in advice.idea_signals(signals, [holding("HELD", 1)])] == ["NEW"]


def test_newer_predictions_count_more():
    now = datetime(2026, 3, 10, tzinfo=UTC)

    def row(up, down, age):
        return SimpleNamespace(
            entity_id="X", entity_name="X", horizon="5d", created_at=now - timedelta(days=age),
            direction_probabilities={"up": up, "down": down, "flat": None},
            expected_return={"mean": 1.0, "p05": -3.29, "p95": 3.29, "is_percentage": True},
            confidence=0.6, calibrated_confidence=None, related_news_ids=["n"])

    result = advice.combine_predictions([row(0.7, 0.1, 0), row(0.1, 0.7, 8)], now)["X"]
    assert result.score == pytest.approx(0.6 * (1 - 0.25) / 1.25)
    assert result.sigma_pct == pytest.approx(4.0)
    assert result.latest_news_id == "n"


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session
        session.rollback()


@pytest.mark.requires_database
def test_trades_are_stored_changed_and_protected(db):
    symbol = f"T{uuid.uuid4().hex[:8].upper()}"
    broker = f"Broker {symbol}"
    common = {"symbol": symbol.lower(), "currency": "EUR"}
    bought = save_transaction(db, **common, broker=broker, kind="buy", traded_on="2026-03-02",
                              price=80, amount=100, quote={"name": "Test AG", "sector": "Energy"})
    sold = save_transaction(db, **common, broker=f" {broker.upper()} ", kind="sell",
                            traded_on="2026-03-03", quantity=1.25, price=90)
    assert sold.broker == broker  # the same account, whatever the spelling
    assert (bought.symbol, bought.quantity) == (symbol, Decimal("1.25"))

    with pytest.raises(PortfolioInputError), db.begin_nested():
        delete_transaction(db, bought.transaction_id)
    with pytest.raises(PortfolioInputError), db.begin_nested():
        save_transaction(db, **common, broker=broker, kind="buy", traded_on="2026-03-02",
                         quantity=1, price=80, transaction_id=bought.transaction_id)
    delete_transaction(db, sold.transaction_id)
    delete_transaction(db, bought.transaction_id)
    assert db.scalars(select(PortfolioTransaction).where(PortfolioTransaction.symbol == symbol)).all() == []


def test_a_split_keeps_the_cost_and_dividends_are_net_of_tax():
    ledger = replay([
        trade("buy", 2, 100), trade("split", 4, 0, day=1), trade("sell", 3, 30, day=1),
        trade("dividend", 1, 10, day=2, fee="2.5"),
    ])
    lot, = ledger.open_lots["ACME", "A"]
    assert (lot.quantity, lot.unit_cost) == (5, 25)
    assert ledger.sales[0].lots[0].unit_cost == 25
    assert ledger.dividends[0].amount == Decimal("7.5")
    with pytest.raises(PortfolioInputError):
        replay([trade("split", 4, 0), trade("buy", 1, 1, day=1)])


def _portfolio_with_split(monkeypatch, trades):
    today = date.today()
    days = pd.date_range(today - timedelta(days=3), today)
    bars = pd.DataFrame({"Close": [25.0, 25, 26, 26], "Stock Splits": [0, 0, 4.0, 0]}, index=days)
    monkeypatch.setattr(valuation.market_data, "warm_up", lambda *_, **__: None)
    monkeypatch.setattr(valuation.market_data, "get_historical_data", lambda *_, **__: bars.copy())
    monkeypatch.setattr(valuation.market_data, "get_live_price", lambda _: {"price": 26.0, "currency": "EUR"})
    return valuation.Portfolio("EUR", [], replay(trades), trades, {}, CurrencyConverter("EUR"))


def test_history_counts_shares_from_before_a_split_as_todays_shares(monkeypatch):
    offset = (date.today() - DAY).days
    portfolio = _portfolio_with_split(
        monkeypatch, [trade("buy", 1, 100, day=offset - 3), trade("split", 4, 0, day=offset - 1)])
    frame, _ = valuation.value_history(portfolio)
    assert list(frame["value"]) == [100, 100, 104, 104]
    assert valuation.unrecorded_splits(portfolio) == []


@pytest.mark.parametrize("quantity, price, missing", [(1, 101, True), (4, 25.2, False)])
def test_only_purchases_with_old_numbers_need_a_split(monkeypatch, quantity, price, missing):
    offset = (date.today() - DAY).days
    portfolio = _portfolio_with_split(monkeypatch, [trade("buy", quantity, price, day=offset - 3)])
    assert bool(valuation.unrecorded_splits(portfolio)) is missing


@pytest.mark.parametrize("text, expected", [
    ("1.234,56", "1234.56"), ("1,234.56", "1234.56"), ("0,5", "0.5"), ("41.2537", "41.2537"),
    ("1.234.567", "1234567"), ("", None),
])
def test_numbers_in_both_notations(text, expected):
    assert portfolio_csv.parse_number(text) == expected


def test_csv_with_german_headers():
    content = ("Datum;Typ;ISIN;Broker;Menge;Kurs;Gebühr;Währung\n"
               "31.03.2026;Kauf;ie00b4l5y983;ING;1,5;98,20;4,90;EUR\n\n").encode("cp1252")
    (line, row), = portfolio_csv.read_rows(content)
    assert line == 2
    assert (row["kind"], row["traded_on"], row["symbol"]) == ("buy", date(2026, 3, 31), "IE00B4L5Y983")
    assert (row["quantity"], row["price"], row["fee"], row["amount"]) == ("1.5", "98.20", "4.90", None)


@pytest.mark.parametrize("content, message", [
    (b"date,type\n", "no column"), (b"date,type,symbol,broker\n", "no trades"),
    (b"date,type,symbol,broker\n2026-01-01,gift,A,B\n", "Line 2"),
    (b"date,type,symbol,broker\n01/02/2026,buy,A,B\n", "Line 2"),
])
def test_unreadable_files_name_the_problem(content, message):
    with pytest.raises(PortfolioInputError, match=message):
        portfolio_csv.read_rows(content)


@pytest.mark.requires_database
def test_import_is_repeatable_and_matches_the_export(db):
    symbol = f"T{uuid.uuid4().hex[:8].upper()}"
    content = (
        "date,type,symbol,broker,quantity,price,amount,fee,currency\n"
        # The sale comes first: the order of the lines does not matter
        f"2026-03-04,sell,{symbol},X {symbol},5,30,,1,EUR\n"
        f"2026-03-02,buy,{symbol},X {symbol},1,100,,0,EUR\n"
        f"2026-03-02,buy,{symbol},X {symbol},1,100,,0,EUR\n"
        f"2026-03-03,split,{symbol},X {symbol},4,,,,EUR\n"
        f"2026-03-05,dividend,{symbol},X {symbol},,,10,2,EUR\n").encode()
    assert portfolio_csv.import_rows(db, portfolio_csv.read_rows(content), {}) == (5, 0)
    assert portfolio_csv.import_rows(db, portfolio_csv.read_rows(content), {}) == (0, 5)
    own = db.scalars(select(PortfolioTransaction).where(PortfolioTransaction.symbol == symbol)).all()
    exported = portfolio_csv.export_trades(own).encode()
    assert portfolio_csv.import_rows(db, portfolio_csv.read_rows(exported), {}) == (0, 5)


def test_the_layout_has_no_list_inside_a_list():
    """React refuses to draw such a card, and everything in it is missing."""
    from dash.development.base_component import Component

    from src.gui.tabs.portfolio import create_layout

    def check(component):
        children = getattr(component, "children", None)
        for child in children if isinstance(children, (list, tuple)) else [children]:
            assert not isinstance(child, (list, tuple)), component
            if isinstance(child, Component):
                check(child)

    check(create_layout())


@pytest.mark.parametrize("period, days", [("1M", 31), ("1Y", 200), ("All", 200), (None, 200)])
def test_the_chart_can_show_the_last_days_only(period, days):
    from src.gui.tabs.portfolio import _last_days

    frame = pd.DataFrame({"value": range(200)}, index=pd.date_range("2026-01-01", periods=200))
    shown = _last_days(frame, period)
    assert len(shown) == days and shown.index[-1] == frame.index[-1]
    assert _last_days(pd.DataFrame(columns=["value"]), period).empty


@pytest.mark.parametrize("by, expected", [
    ("value", ["B", "A", "C"]), ("gain", ["A", "B", "C"]), ("name", ["A", "B", "C"]), (None, ["B", "A", "C"]),
])
def test_holdings_are_sorted_with_unknown_figures_last(by, expected):
    from src.gui.tabs.portfolio import _sorted

    holdings = [holding("C", None, cost=5), holding("A", 100, cost=10), holding("B", 200, cost=190)]
    assert [h.symbol for h in _sorted(holdings, by)] == expected


@pytest.mark.requires_database
def test_cash_is_kept_per_broker_and_currency(db):
    broker = f"Bank {uuid.uuid4().hex[:8]}"

    def balances():
        return {c.currency: c.amount for c in db.scalars(
            select(PortfolioCash).where(PortfolioCash.broker == broker).execution_options(populate_existing=True))}

    set_cash(db, broker=broker, currency="EUR", amount=10)
    set_cash(db, broker=broker.upper(), currency="EUR", amount="25.5")
    set_cash(db, broker=broker, currency="USD", amount=3)
    assert balances() == {"EUR": Decimal("25.5"), "USD": 3}
    set_cash(db, broker=broker, currency="USD", amount=0)
    assert balances() == {"EUR": Decimal("25.5")}
    with pytest.raises(PortfolioInputError):
        set_cash(db, broker=broker, currency="EUR", amount=None)


@pytest.mark.parametrize("edge, expected", [(5.0, "worked"), (-5.0, "worked the wrong way"), (0.0, "no clear effect")])
def test_evaluation_recognizes_useful_and_useless_signals(edge, expected):
    """Prices that do or do not follow the signal, with the same noise."""
    rng = np.random.default_rng(3)
    now = datetime(2026, 12, 1, 22, tzinfo=UTC)
    days = pd.bdate_range(end="2026-12-01", periods=260)
    bars, predictions = {}, []
    for number in range(30):
        name, rising = f"S{number}", number % 2 == 0
        drift = (edge if rising else -edge) / 20 / 100
        bars[name] = pd.DataFrame({"Close": 100 * np.exp(np.cumsum(rng.normal(drift, 0.01, len(days))))}, index=days)
        predictions += [SimpleNamespace(
            entity_id=name, entity_name=name, horizon="20d", created_at=now - timedelta(days=7 * week + 1),
            direction_probabilities={"up": 0.6, "down": 0.2} if rising else {"up": 0.2, "down": 0.6},
            expected_return={"mean": 1.0, "is_percentage": True}, confidence=0.5,
            calibrated_confidence=None, related_news_ids=None) for week in range(32)]
    observations = evaluation.observe(predictions, bars, 30, now)
    assert 24 <= len(observations) <= 26  # the last weeks have no 20 sessions yet
    excess, count = evaluation.weekly_excess(observations, 0.1)
    assert count == 15 * len(observations)
    assert evaluation.verdict(excess, buy=True) == expected


def test_benchmark_invests_and_sells_like_the_portfolio(monkeypatch):
    today = date.today()
    days = pd.date_range(today - timedelta(days=3), today)
    prices = {"ACME": [10.0, 11, 12, 13], valuation.BENCHMARK: [100.0, 110, 120, 200]}
    monkeypatch.setattr(valuation.market_data, "warm_up", lambda *_, **__: None)
    monkeypatch.setattr(valuation.market_data, "get_historical_data",
                        lambda symbol, **__: pd.DataFrame({"Close": prices[symbol]}, index=days))
    monkeypatch.setattr(valuation.market_data, "get_live_price", lambda s: {"price": prices[s][-1], "currency": "EUR"})
    offset = (today - DAY).days
    trades = [trade("buy", 2, 50, day=offset - 3), trade("sell", 1, 12, day=offset - 1)]
    portfolio = valuation.Portfolio("EUR", [], replay(trades), trades, {}, CurrencyConverter("EUR"))
    frame, _ = valuation.value_history(portfolio)
    assert list(frame["benchmark"]) == [100, 110, 60, 100]


@pytest.mark.parametrize("price, currency, warned", [(1.2, "GBP", False), (126, "GBP", True), (0.3, "GBP", True)])
def test_a_price_in_pence_entered_as_pounds_is_noticed(monkeypatch, price, currency, warned):
    days = pd.date_range(date.today() - timedelta(days=5), date.today())
    monkeypatch.setattr(valuation.market_data, "get_historical_data",
                        lambda *_, **__: pd.DataFrame({"Close": [126.0] * 6}, index=days))
    quote = {"price": 126.0, "currency": "GBp"}
    assert bool(valuation.unusual_price(quote, "VOD.L", price, currency, date.today())) is warned
    assert valuation.unusual_price(None, "VOD.L", price, currency, date.today()) is None


def test_results_are_grouped_by_year():
    trades = [trade("buy", 4, 10), trade("sell", 1, 15, day=1), trade("sell", 1, 8, day=400),
              trade("dividend", 1, 3, day=401, fee=1)]
    ledger = replay(trades)
    portfolio = valuation.Portfolio("EUR", [], ledger, trades, {}, CurrencyConverter("EUR"))
    assert valuation.results_by_year(portfolio, ledger.sales, ledger.dividends) == {2027: (-2, 2), 2026: (5, 0)}


@pytest.mark.parametrize("count, rate, failing", [(0, None, False), (50, 0.2, False), (500, 0.5, True), (500, 0.55, False)])
def test_signals_fail_only_with_enough_evidence(count, rate, failing):
    assert advice.signals_fail(count, rate) is failing


@pytest.mark.requires_database
def test_a_new_trade_keeps_the_news_ticker(db):
    symbol = f"T{uuid.uuid4().hex[:8].upper()}"
    common = {"symbol": symbol, "broker": "X", "kind": "buy", "traded_on": "2026-03-02",
              "quantity": 1, "price": 1, "check": False}
    save_transaction(db, **common, prediction_ticker="sap")
    db.flush()
    save_transaction(db, **common)
    assert db.get(PortfolioAsset, symbol).prediction_ticker == "SAP"
    save_transaction(db, **common, prediction_ticker="")
    assert db.get(PortfolioAsset, symbol).prediction_ticker is None
