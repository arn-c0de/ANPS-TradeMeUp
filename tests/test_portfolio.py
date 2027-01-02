"""The user's portfolio: trades, gains, valuation and suggestions."""
import ast
import base64
import csv
import io
import re
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import dash
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select

from scripts import evaluate_portfolio_signals as evaluation
from src.models.database import SessionLocal
from src.models.portfolio import PortfolioAsset, PortfolioCash, PortfolioTransaction
from src.services import portfolio_advice as advice
from src.services import portfolio_csv, portfolio_paste
from src.services import portfolio_valuation as valuation
from src.services.portfolio_advice import Candidate, Limits, Signal
from src.services.portfolio_ledger import (
    PortfolioInputError,
    complete_amounts,
    delete_transaction,
    replay,
    save_transaction,
    set_cash,
    set_trade_dates,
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
    periods = []
    monkeypatch.setattr(valuation.market_data, "get_historical_data",
                        lambda *_, period, **__: periods.append(period) or pd.DataFrame(
                            {"Close": [0.8, 0.9]}, index=days))
    monkeypatch.setattr(valuation.market_data, "get_live_price", lambda _: {"price": 1.0})
    fx = CurrencyConverter("EUR")
    lots = replay([trade("buy", 10, 10, currency="USD")]).open_lots["ACME", "A"]
    assert fx.cost(lots) == pytest.approx(80)
    assert fx.rate("USD", date(2026, 3, 8)) == 0.9  # Sunday: the last known rate
    assert fx.rate("USD") == 1.0
    assert fx.rate("EUR", DAY) == 1.0
    assert periods == ["max"]  # ten years gave older purchases the rate of the first day loaded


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


def test_purchases_of_one_day_show_the_past_of_the_holdings(monkeypatch):
    today = date.today()
    days = pd.date_range(today - timedelta(days=3), today)
    monkeypatch.setattr(valuation.market_data, "warm_up", lambda *_, **__: None)
    monkeypatch.setattr(valuation.market_data, "get_historical_data",
                        lambda symbol, **__: None if symbol == "GONE" else pd.DataFrame(
                            {"Close": [10.0, 11, 12, 13]}, index=days))
    monkeypatch.setattr(valuation.market_data, "get_live_price",
                        lambda _: {"price": 13.0, "currency": "EUR"})
    held = [replace(holding("ACME", 26), quantity=2.0), holding("GONE", 5), holding("ACME", 13, broker="B")]
    portfolio = valuation.Portfolio("EUR", held, replay([]), [], {}, CurrencyConverter("EUR"))
    frame, missing = valuation.holdings_history(portfolio, days=3)
    assert list(frame["value"]) == [30, 33, 36, 39]
    assert list(frame["benchmark"]) == [30, 33, 36, 39]
    assert missing == ["GONE"]
    assert list(valuation.holdings_history(portfolio, brokers={"B"}, days=3)[0]["value"]) == [10, 11, 12, 13]
    assert valuation.holdings_history(portfolio, symbols={"GONE"}, days=3)[0].empty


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


@pytest.mark.requires_database
def test_dates_of_trades_change_together_or_not_at_all(db):
    symbol = f"T{uuid.uuid4().hex[:8].upper()}"
    common = {"symbol": symbol, "broker": f"Broker {symbol}", "currency": "EUR", "price": 10}
    bought = save_transaction(db, **common, kind="buy", traded_on="2026-03-02", quantity=2)
    sold = save_transaction(db, **common, kind="sell", traded_on="2026-03-03", quantity=1)
    ids = (bought.transaction_id, sold.transaction_id)

    assert set_trade_dates(db, dict(zip(ids, ("2025-01-15", "2026-03-03"), strict=True))) == [bought]
    assert bought.traded_on == date(2025, 1, 15)
    assert set_trade_dates(db, {ids[0]: "2025-01-15"}) == []
    for days in (("2026-03-04", "2026-03-03"), ("2025-01-15", ""),
                 ("2025-01-15", (date.today() + timedelta(days=1)).isoformat())):
        with pytest.raises(PortfolioInputError), db.begin_nested():
            set_trade_dates(db, dict(zip(ids, days, strict=True)))
    assert (bought.traded_on, sold.traded_on) == (date(2025, 1, 15), date(2026, 3, 3))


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


@pytest.mark.parametrize("numbers, quantity, price", [
    ("1.000;98,20", "1000", "98.20"), ("10;1.250,00", "10", "1250.00"), ("1.000;1.234.567", "1000", "1234567"),
    ("1,000;98.20", "1000", "98.20"), ("1.125;98.20", "1.125", "98.20"), ("0,125;1.250", "0.125", "1250"),
])
def test_the_file_shows_what_a_separator_means(numbers, quantity, price):
    """1.000 shares of a German file were stored as a single one."""
    [(_, row)] = portfolio_csv.read_rows(
        f"date;type;symbol;broker;quantity;price\n2026-03-02;buy;ACME;X;{numbers}".encode())
    assert (row["quantity"], row["price"]) == (quantity, price)


@pytest.mark.parametrize("numbers", ["1.000;50", "1,000;50", "1.000;50\n2026-03-02;buy;ACME;X;1,5;2.5"])
def test_a_number_with_two_meanings_is_not_guessed(numbers):
    with pytest.raises(PortfolioInputError, match="Line 2: 1.000 can mean 1.000 or 1000"):
        portfolio_csv.read_rows(
            f"date;type;symbol;broker;quantity;price\n2026-03-02;buy;ACME;X;{numbers}".encode())


def test_own_export_keeps_three_decimals():
    item = trade("buy", "1.125", 50)
    item.note = None
    content = portfolio_csv.export_trades([item])
    [(_, row)] = portfolio_csv.read_rows(content.encode())
    assert Decimal(row["quantity"]) == Decimal("1.125")


def test_pasted_list_shows_what_a_separator_means():
    positions, _ = portfolio_paste.read_positions("Acme 1.000 98,20\nGlobex 12 1.250")
    assert [(p.first, p.second) for p in positions] == [(1000, Decimal("98.20")), (12, 1250)]
    assert not any(p.unclear for p in positions)
    positions, _ = portfolio_paste.read_positions("Acme 1.000 98\nGlobex 12 50")
    assert [p.unclear for p in positions] == [True, False]


def test_preview_points_out_an_unclear_number(monkeypatch):
    from contextlib import nullcontext

    from src.gui.tabs.portfolio import forms

    monkeypatch.setattr(forms, "get_scoped_session",
                        lambda: nullcontext(SimpleNamespace(execute=lambda _statement: [("ACME", "Acme")])))
    monkeypatch.setattr(forms.market_data, "get_live_price", lambda symbol: None)
    shown = [str(forms._paste_preview(portfolio_paste.read_positions(text)[0], "quantity", "EUR", DAY))
             for text in ("Acme 1.000 98", "Acme 1.000 98,20")]
    assert ["Unclear separator" in text for text in shown] == [True, False]


def _callbacks(register):
    """The callbacks of a part of the tab by name, without an app."""
    found = {}

    def callback(*_args, **_kwargs):
        return lambda function: found.setdefault(function.__name__, function)

    register(SimpleNamespace(callback=callback))
    return found


@pytest.fixture
def actions(db, monkeypatch):
    """Import, cash and date callbacks on a session that is rolled back, without quotes."""
    from contextlib import contextmanager

    from src.gui.tabs.portfolio import trade_callbacks

    @contextmanager
    def session():
        with db.begin_nested():
            yield db

    monkeypatch.setattr(trade_callbacks, "get_scoped_session", session)
    monkeypatch.setattr(trade_callbacks, "_find_symbol", lambda text: (text, None))
    monkeypatch.setattr(trade_callbacks.market_data, "get_live_price", lambda symbol: None)
    return {**_callbacks(trade_callbacks.register_trade_callbacks),
            **_callbacks(trade_callbacks.register_transfer_callbacks),
            **_callbacks(trade_callbacks.register_date_callbacks)}


def _upload(*lines):
    content = "\n".join(("date;type;symbol;broker;quantity;price", *lines))
    return "data:text/csv;base64," + base64.b64encode(content.encode()).decode()


@pytest.mark.requires_database
def test_import_from_the_tab_stores_all_trades_or_none(db, actions):
    symbol = f"T{uuid.uuid4().hex[:8].upper()}"
    own = select(PortfolioTransaction).where(PortfolioTransaction.symbol == symbol)
    buy = f"2026-03-02;buy;{symbol};X {symbol};1.000;98,20"

    alert, changed, contents = actions["import_csv"](_upload(buy, f"2026-03-03;sell;{symbol};X {symbol};2.000;99,00"), 4)
    assert "Nothing was imported" in alert.children and "only 1,000 held" in alert.children
    assert (changed, contents, db.scalars(own).all()) == (dash.no_update, None, [])

    _, changed, _ = actions["import_csv"](_upload(buy), 4)
    [item] = db.scalars(own)
    assert (item.quantity, item.price, changed) == (1000, Decimal("98.20"), 5)


@pytest.mark.requires_database
def test_dates_from_the_tab_are_refused_together(db, actions):
    symbol = f"T{uuid.uuid4().hex[:8].upper()}"
    actions["import_csv"](_upload(f"2026-03-02;buy;{symbol};X {symbol};5;10", f"2026-03-04;sell;{symbol};X {symbol};5;11"), 0)
    trades = {t.kind: t for t in db.scalars(select(PortfolioTransaction).where(PortfolioTransaction.symbol == symbol))}
    ids = [{"index": str(trades[kind].transaction_id)} for kind in ("buy", "sell")]

    is_open, alert, _, _ = actions["save_dates"](1, ["2026-03-05", "2026-03-04"], ids, 0)
    assert is_open is dash.no_update and "only 0 held" in alert.children
    db.expire_all()
    assert trades["buy"].traded_on == date(2026, 3, 2)

    is_open, _, _, changed = actions["save_dates"](1, ["2026-03-05", "2026-03-06"], ids, 0)
    assert (is_open, changed, trades["buy"].traded_on) == (False, 1, date(2026, 3, 5))


@pytest.mark.requires_database
def test_cash_from_the_tab_names_wrong_input(db, actions):
    broker = f"X {uuid.uuid4().hex[:8]}"
    error, _, changed = actions["save_cash"](1, broker, None, "EUR", 0)
    assert "Enter the amount" in error.children and changed is dash.no_update
    assert actions["save_cash"](1, broker, 12.5, "EUR", 0) == (None, None, 1)
    assert db.get(PortfolioCash, (broker, "EUR")).amount == Decimal("12.5")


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
    (b"date,type,symbol,ticker,broker\n", "duplicate columns for: symbol"),
    (b"date,type,symbol,broker,fee,Gebuehr\n", "duplicate columns for: fee"),
    (b"date,type,symbol,broker\n2026-01-01,buy,A,B,extra\n", "Line 2: a value has no matching column"),
    (b'date,type,symbol,broker\n2026-01-01,buy,A,"unfinished', "Line 2: invalid CSV format"),
])
def test_unreadable_files_name_the_problem(content, message):
    with pytest.raises(PortfolioInputError, match=message):
        portfolio_csv.read_rows(content)


def test_csv_accepts_missing_optional_fields_and_empty_padding():
    content = b"date,type,symbol,broker,quantity,price,fee\r2026-01-01,buy,A,B,1,10\r2026-01-02,buy,A,B,2,11,,\r"
    first, second = portfolio_csv.read_rows(content)
    assert (first[1]["quantity"], second[1]["quantity"]) == ("1", "2")
    assert first[1]["fee"] is second[1]["fee"] is None


def test_portfolio_csv_checks_size_before_parsing(monkeypatch):
    monkeypatch.setattr(portfolio_csv, "MAX_CSV_BYTES", 8)
    with pytest.raises(PortfolioInputError, match="size limit"):
        portfolio_csv.read_rows(b"x" * 9)


@pytest.mark.parametrize("note", ["=1+1", "＠name", "\ufeff+1", "Text: literal", "two\rlines"])
def test_portfolio_csv_escapes_text_and_reimports_it(note):
    item = trade("buy", 1, 10, broker="@Broker")
    item.note = note
    content = portfolio_csv.export_trades([item])
    cells = next(csv.DictReader(io.StringIO(content)))
    assert cells["broker"] == "Text: @Broker"
    assert cells["note"] == (note if note == "two\rlines" else f"Text: {note}")
    [(_, row)] = portfolio_csv.read_rows(content.encode())
    assert (row["broker"], row["note"]) == (item.broker, note)


def test_pasted_portfolio_only_sends_identifiers_to_yahoo(monkeypatch):
    from contextlib import nullcontext

    from src.gui.tabs.portfolio import forms

    db = SimpleNamespace(execute=lambda _statement: [("ACME", "Acme Ltd")])
    monkeypatch.setattr(forms, "get_scoped_session", lambda: nullcontext(db))
    lookups, quotes = [], []

    def find_symbol(identifier):
        lookups.append(identifier)
        return "ISIN-TICKER"

    monkeypatch.setattr(forms.market_data, "find_symbol", find_symbol)
    monkeypatch.setattr(forms.market_data, "get_live_price", quotes.append)
    positions, _ = portfolio_paste.read_positions("Acme Ltd 2 10\nPrivate label 3 20\nUS0378331005 1 4")
    forms._paste_preview(positions, "quantity", "EUR", DAY)

    assert lookups == ["US0378331005"]
    assert quotes == ["ACME", "ISIN-TICKER"]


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
    from src.gui.tabs.portfolio.views import _last_days

    frame = pd.DataFrame({"value": range(200)}, index=pd.date_range("2026-01-01", periods=200))
    shown = _last_days(frame, period)
    assert len(shown) == days and shown.index[-1] == frame.index[-1]
    assert _last_days(pd.DataFrame(columns=["value"]), period).empty


@pytest.mark.parametrize("by, expected", [
    ("value", ["B", "A", "C"]), ("gain", ["A", "B", "C"]), ("name", ["A", "B", "C"]), (None, ["B", "A", "C"]),
])
def test_holdings_are_sorted_with_unknown_figures_last(by, expected):
    from src.gui.tabs.portfolio.views import _sorted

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


ROOT = Path(__file__).resolve().parents[1]
PORTFOLIO_FILES = {
    "src/models/portfolio.py", "src/models/__init__.py",
    *(f"src/gui/tabs/portfolio/{name}.py" for name in (
        "__init__", "advice", "common", "crisis", "entry", "forms", "layout", "news", "overview_callbacks", "trade_callbacks", "views")),
    "src/gui/tabs/portfolio_simulation.py", "src/gui/tabs/dashboard_portfolio.py",
    *(f"src/gui/tabs/trade/{name}.py" for name in ("__init__", "callbacks", "data", "layout", "reminder", "views")),
    "src/services/day_trading.py",
    *(f"src/services/portfolio_{name}.py" for name in (
        "advice", "crisis", "csv", "ledger", "paste", "simulation", "valuation")),
}
_PRIVATE_PORTFOLIO_REFERENCES = re.compile(
    r"Portfolio(Transaction|Asset|Cash)\b|portfolio_(transactions|assets|cash)\b"
    r"|portfolio_(ledger|valuation|csv)\b|load_portfolio|services\.portfolio_simulation"
)


def _references_private_portfolio(source: str) -> bool:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and ast.get_docstring(node, clean=False) is not None
        ):
            del node.body[0]
    return bool(_PRIVATE_PORTFOLIO_REFERENCES.search(ast.unparse(tree)))


def test_portfolio_reference_check_ignores_docs_but_checks_imports_and_sql():
    assert not _references_private_portfolio('"""References portfolio_ledger in the documentation."""')
    assert _references_private_portfolio("from src.services import portfolio_ledger")
    assert _references_private_portfolio('query = "SELECT * FROM portfolio_transactions"')


def test_only_the_portfolio_tab_reads_portfolio_data():
    """Agents, LLM prompts and the API must not get at the user's trades."""
    users = {
        str(path.relative_to(ROOT)) for folder in ("src", "scripts") for path in (ROOT / folder).rglob("*.py")
        if _references_private_portfolio(path.read_text(encoding="utf-8"))
    }
    # seed.py only writes made-up trades, and only to the temporary database of the screenshots
    scripts = {"scripts/db/init_database.py", "scripts/dev/screenshots/seed.py"}
    assert users - scripts <= PORTFOLIO_FILES


def test_portfolio_code_has_no_other_way_out():
    """No LLM, network client or log; prices come from market_data, which gets symbols only."""
    outlets = re.compile(r"llm_service|activity_logger|^\s*(?:import|from) "
                         r"(?:logging|requests|httpx|urllib|socket|smtplib|yfinance|openai|anthropic)\b", re.M)
    for name in PORTFOLIO_FILES:
        assert not outlets.search((ROOT / name).read_text(encoding="utf-8")), name


def test_exported_trades_are_ignored_by_git():
    assert "*.csv" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_pasted_lists_of_both_kinds():
    positions, ignored = portfolio_paste.read_positions(
        "My bank\n\nAcme, 7x 11,11\nFonds B3 eur 33x 1.222,22 €\nGlobex\t-44,44\t55,55\nInitech +5 % 7.5\n")
    assert [(p.name, str(p.first), str(p.second)) for p in positions] == [
        ("Acme", "7", "11.11"), ("Fonds B3 eur", "33", "1222.22"),
        ("Globex", "-44.44", "55.55"), ("Initech", "5", "7.5")]
    assert ignored == ["My bank"]


def test_quantity_and_price_follow_from_gain_and_value():
    quantity, price = portfolio_paste.from_gain_and_value(Decimal("25"), Decimal("50"), 100.0)
    assert (quantity, price) == (Decimal("0.5"), 80)
    with pytest.raises(PortfolioInputError):
        portfolio_paste.from_gain_and_value(Decimal("-100"), Decimal("50"), 100.0)


def test_an_exact_company_name_wins_and_doubt_is_shown():
    found = [("ENR.DE", "Siemens Energy AG"), ("SIE.DE", "Siemens Aktiengesellschaft"), ("SMMNY", "Siemens AG"),
             ("SHL.DE", "Siemens Healthineers AG")]
    assert portfolio_paste.choose_security("siemens", found) == ("SIE.DE", [])
    assert portfolio_paste.choose_security("sie.de", found) == ("SIE.DE", [])
    symbol, others = portfolio_paste.choose_security("siemens x", found)
    assert (symbol, [name for name, _ in others]) == ("ENR.DE", ["SIE.DE", "SHL.DE"])
    assert portfolio_paste.choose_security("siemens", []) == (None, [])
    assert portfolio_paste.same_name("siemens", found[:1]) is None


def test_news_are_found_by_company_name():
    def named(symbol, name, ticker=None):
        return replace(holding(symbol, 1), name=name, prediction_ticker=ticker or symbol)

    signals = {ticker: replace(signal(ticker, 0.3), name=name) for ticker, name in (
        ("SAP", "SAP"), ("DTE", "DTE Energy"), ("IFNNY", "Infineon"), ("SIEGY", "Siemens"),
        ("X1", "Twin Corp"), ("X2", "Twin"))}
    linked = advice.link_news([
        named("SAP.DE", "SAP SE"), named("DTE.DE", "Deutsche Telekom AG"),
        named("IFX.DE", "Infineon Technologies AG"), named("ENR.DE", "Siemens Energy AG"),
        named("TWN.DE", "Twin AG"), named("SIE.DE", "Siemens AG", "OWN"),
    ], signals)
    assert [h.prediction_ticker for h in linked] == ["SAP", "DTE.DE", "IFNNY", "ENR.DE", "TWN.DE", "OWN"]


def test_wild_prices_get_smaller_amounts():
    candidates = [Candidate("CALM", "Energy", False, signal("CALM", 0.5, sigma=5)),
                  Candidate("WILD", "Healthcare", False, signal("WILD", 0.5, sigma=25))]
    orders = advice.allocate(5000, candidates, 10_000, {}, Limits(risk=0.01))
    # 25% of 400 is the 1% of the portfolio that may be at risk
    assert orders == {"CALM": pytest.approx(1000), "WILD": pytest.approx(400)}


def test_whole_shares_leave_what_is_too_expensive():
    candidates = [Candidate("DEAR", "Energy", False, signal("DEAR", 0.5), price=900),
                  Candidate("CHEAP", "Healthcare", False, signal("CHEAP", 0.4), price=70),
                  Candidate("UNKNOWN", "Utilities", False, signal("UNKNOWN", 0.4))]
    orders = advice.allocate(500, candidates, 10_000, {}, Limits(), advice.OrderRules(whole_shares=True))
    assert orders == {"CHEAP": 490}


def test_orders_are_worth_their_fees():
    rules = advice.OrderRules(fee=2)
    candidates = [Candidate(str(i), f"S{i}", False, signal(str(i), 0.3)) for i in range(5)]
    orders = advice.allocate(900, candidates, 10_000, {}, Limits(), rules)
    assert len(orders) == 2 and min(orders.values()) >= rules.smallest == 400
    assert advice.allocate(399, candidates, 10_000, {}, Limits(), rules) == {}


def test_sales_of_whole_shares_never_exceed_the_holding():
    held = replace(holding("DOWN", 900), quantity=3.0)
    for part, shares in ((held, 1), (replace(held, quantity=0.5), 0.5)):
        result, _ = advice.advise([part], {"DOWN": signal("DOWN", -0.3)}, [], 20_000, Limits(),
                                  advice.OrderRules(whole_shares=True))
        assert result[0].action == "reduce"
        assert result[0].amount / (part.value / part.quantity) == pytest.approx(shares)


def _single_advice(held, score=None, limits=Limits(), **rules):
    signals = {} if score is None else {held.symbol: signal(held.symbol, score)}
    return advice.advise([held], signals, [], 0, limits, advice.OrderRules(**rules), capital=10_000)[0][0]


def test_suggested_sales_are_worth_their_fee():
    """With a fee of 1, the smallest sensible order is 200."""
    assert _single_advice(holding("BIG", 1002), fee=1).action == "hold"
    big = _single_advice(holding("BIG", 1250), fee=1)
    assert (big.action, big.amount) == ("overweight", 250)
    for value, sold in ((60, 60), (500, 200), (900, 225)):
        item = _single_advice(holding("DOWN", value), -0.5, fee=1)
        assert (item.action, item.amount) == ("reduce", sold)


def test_suggested_sales_of_whole_shares_are_worth_their_fee():
    held = replace(holding("DOWN", 540), quantity=6.0)  # 90 each
    assert _single_advice(held, -0.5, fee=1, whole_shares=True).amount == pytest.approx(270)


@pytest.fixture
def plan(monkeypatch):
    """Builds a plan from made-up holdings, without database and network."""
    from contextlib import nullcontext

    held = [replace(holding("UP", 500), quantity=10.0), holding("DOWN", 400, "Energy"),
            holding("ETF", 9000, "Funds", "ETF")]
    signals = {s.entity_id: s for s in (signal("UP", 0.3), signal("DOWN", -0.3), signal("NEW", 0.4),
                                        signal("WEAK", 0.01))}
    monkeypatch.setattr(advice, "load_portfolio", lambda base: SimpleNamespace(
        holdings=held, cash_value=lambda: 1500.0, cash=[], transactions=[], fx=SimpleNamespace(rate=lambda currency: 0.5)))
    monkeypatch.setattr(advice, "get_scoped_session", lambda: nullcontext())
    monkeypatch.setattr(advice, "load_signals", lambda db: signals)
    monkeypatch.setattr(advice, "market_data", SimpleNamespace(get_multiple_quotes=lambda symbols: {
        s: {"price": 80.0, "currency": "USD", "sector": "Healthcare", "asset_type": "EQUITY"} for s in symbols}))

    def build(budget=None, hits=(500, 0.55)):
        monkeypatch.setattr(advice, "load_hit_rate", lambda db: hits)
        return advice.make_plan("EUR", budget, Limits(), advice.OrderRules())
    return build


def test_without_a_budget_the_cash_is_invested(plan):
    result = plan()
    assert result.budget == 1500 and 0 < result.spent <= 1500
    assert result.ideas[0].price == 40
    assert plan(budget=0).spent == 0
    assert plan(hits=(500, 0.45)).spent == 0


def test_limits_count_all_cash_even_if_only_a_part_is_invested(plan):
    result = plan(budget=100)
    assert result.capital == 9900 + 1500
    assert plan(hits=(500, 0.45)).capital == result.capital


def test_failing_signals_are_no_reason_to_sell(plan):
    from src.gui.tabs.portfolio.advice import _advice_reasons

    def down(hits):
        result = plan(hits=hits)
        return result, next(item for item in result.advice if item.holding.symbol == "DOWN")

    assert down((500, 0.55))[1].action == "reduce"
    result, item = down((500, 0.45))
    assert (item.action, item.amount) == ("hold", 0.0)
    assert "coin toss" in _advice_reasons(item, result)[0]
    result, item = down((99, 0.9))
    assert item.action == "hold" and result.spent == 0 and "too few" in _advice_reasons(item, result)[0]
    assert down((100, 0.9))[1].action == "reduce"


def test_an_idea_without_an_amount_has_a_reason(plan):
    result = plan()
    idea = result.ideas[0]
    limited = replace(result, orders={}, limits=Limits(sector=0.0001))
    assert "sector Healthcare" in limited.obstacle(idea)
    assert "one share" in replace(
        result, orders={}, rules=advice.OrderRules(whole_shares=True)).obstacle(replace(idea, price=5000.0))
    assert "no money" in plan(budget=0).obstacle(idea)
    assert "smallest" in plan(budget=20).obstacle(idea)
    assert "coin toss" in plan(hits=(500, 0.45)).obstacle(idea)


def _text(component) -> str:
    if isinstance(component, (list, tuple)):
        return "".join(_text(part) for part in component)
    return _text(component.children) if hasattr(component, "children") else str(component or "")


@pytest.mark.parametrize("entity, budget, hits, expected", [
    ("NEW", None, (500, 0.55), ("Buy for €", "shares", "a month")),
    ("NEW", 0, (500, 0.55), ("no money to invest",)),
    ("NEW", None, (500, 0.45), ("No purchase", "coin toss")),
    ("UP", None, (500, 0.55), ("You hold 10 UP worth €500.00", "Buy more: €", "shares")),
    ("UP", None, (500, 0.45), ("Hold.",)),
    ("DOWN", None, (500, 0.55), ("Reduce by €100.00", "0.25 shares")),
    ("WEAK", None, (500, 0.55), ("not positive enough",)),
    ("NONE", None, (500, 0.55), ("no recent",)),
])
def test_a_prediction_says_what_it_means_for_the_portfolio(plan, entity, budget, hits, expected):
    from src.gui.tabs.portfolio.advice import _for_entity
    text = _text(_for_entity(plan(budget, hits), entity, "EUR"))
    assert all(part in text for part in expected), text


def test_suggestions_show_amount_and_shares(plan, monkeypatch):
    from contextlib import nullcontext

    from src.gui.tabs.portfolio import advice as tab
    result = plan()
    monkeypatch.setattr(tab, "make_plan", lambda *args: result)
    monkeypatch.setattr(tab, "get_scoped_session", lambda: nullcontext())
    monkeypatch.setattr(tab, "load_headlines", lambda db, signals: {})
    monkeypatch.setattr(tab, "load_activity", lambda db: (5, datetime(2027, 1, 2, tzinfo=UTC)))
    text = _text(tab._advice("EUR", None, Limits(), advice.OrderRules()))
    buttons = re.findall(r"'type': 'portfolio-order'[^}]*", str(tab._advice(
        "EUR", None, Limits(), advice.OrderRules())))
    assert len(buttons) == 3  # buy UP, reduce DOWN, buy NEW
    assert any("'sell'" in b and "'quantity': '0.25'" in b and "'broker': 'A'" in b for b in buttons)
    assert "is allocated" in text and "shares at €40.00" in text and "a month" in text


def test_the_exported_image_of_a_prediction_leaves_the_portfolio_out():
    from src.gui.helpers.prediction_details import create_prediction_modal
    parts = create_prediction_modal().children
    assert any(getattr(part, "id", None) == "prediction-portfolio" for part in parts)
    body = next(part for part in parts if getattr(part, "id", None) == "prediction-modal-body")
    assert not getattr(body, "children", None)


def test_evaluation_never_promises_a_date_in_the_past():
    now = datetime(2027, 1, 2, tzinfo=UTC)
    assert "2027-04-17" in evaluation.readiness(now - timedelta(weeks=1), 500, now)
    text = evaluation.readiness(now - timedelta(weeks=22), 28, now)
    assert "Only 28 predictions" in text and "2027-04-24" in text


def test_a_standstill_of_the_predictions_is_pointed_out():
    from src.gui.tabs.portfolio.advice import _activity_note
    now = datetime(2027, 1, 2, 12, tzinfo=UTC)
    assert "worker" not in _text(_activity_note(5, now))
    assert "worker is running" in _text(_activity_note(4, now))
    assert "none yet" in _text(_activity_note(0, None))


@pytest.mark.requires_database
def test_activity_is_read_from_the_predictions(db):
    securities, latest = advice.load_activity(db)
    assert securities >= 0 and (latest is not None or securities == 0)
