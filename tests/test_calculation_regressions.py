"""Calculations that were wrong once, each checked against numbers worked out by hand."""
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from src.agents.ab_testing_agent import ABTestingAgent
from src.agents.meta_strategy_agent import MetaStrategyAgent
from src.agents.prediction_agent import PredictionAgent
from src.agents.surprise_quantification_agent import SurpriseQuantificationAgent
from src.services import portfolio_csv, portfolio_paste
from src.services import portfolio_simulation as simulation
from src.services import portfolio_valuation as valuation
from src.services.horizon_outcomes import forward_return, normalize_daily_bars
from src.services.portfolio_advice import OrderRules
from src.services.portfolio_ledger import replay
from src.services.prediction_performance_service import range_since
from src.simulations.risk_calculations import RiskCalculator
from src.simulations.trading_simulator import TradingSimulationEngine
from src.utils.prediction_math import normal_return_distribution

DAY = date(2026, 3, 2)


# ----- Portfolio -----

@pytest.mark.parametrize("cost_pct, wanted, cash, bought", [
    (0.1, 3, 1000.0, 3),   # the spread does not cost a share
    (0.1, 1, 601.0, 1), (0.1, 3, 250.0, 2), (0.0, 3, 300.0, 3),
])
def test_whole_shares_are_bought_as_decided(cost_pct, wanted, cash, bought):
    settings = simulation.SimulationSettings(rules=OrderRules(0, whole_shares=True), cost_pct=cost_pct)
    account = simulation._Account(settings, cash)
    account.buy(DAY, "ACME", wanted, 600.0 if wanted == 1 else 100.0, "")
    assert account.quantity("ACME") == bought


@pytest.mark.parametrize("amount, price, quantity, shown", [
    (3000.0, 1500.0, "2", "1500"),            # no thousands separator
    (12.345678, 100.0, "0.12345678", "100"),  # not more than is held
    (34.56, 0.00003456, "1000000", "0.00003456"),
])
def test_a_suggestion_fills_the_trade_form_exactly(amount, price, quantity, shown):
    from src.gui.tabs.portfolio.advice import _record_button
    button = str(_record_button("sell", "X", amount, price, "EUR"))
    assert re.findall(r"'(?:quantity|price)': '([^']*)'", button) == [quantity, shown]
    assert float(quantity) * float(shown) == pytest.approx(amount)


def test_cheap_coins_keep_their_purchase_price():
    quantity, price = portfolio_paste.from_gain_and_value(Decimal("25"), Decimal("100"), 0.00002)
    assert (quantity, price) == (5_000_000, Decimal("0.000016"))


@pytest.mark.parametrize("currency, price, fee, stored", [
    ("GBp", "0.755", "0.05", "GBP"), ("GBX", "0.755", "0.05", "GBP"), ("GBP", "75.5", "5", "GBP"),
])
def test_pence_are_imported_as_pounds(currency, price, fee, stored):
    content = f"date,type,symbol,broker,quantity,price,fee,currency\n2026-03-02,buy,VOD.L,A,10,75.5,5,{currency}\n"
    (_, row), = portfolio_csv.read_rows(content.encode())
    assert (row["quantity"], row["price"], row["fee"], row["currency"]) == ("10", price, fee, stored)


def _trade(kind, quantity, price, day, currency="EUR"):
    return SimpleNamespace(
        transaction_id=day, symbol="ACME", broker="A", kind=kind, traded_on=day, quantity=Decimal(quantity),
        price=Decimal(price), fee=Decimal(0), currency=currency, created_at=datetime(2026, 1, 1, tzinfo=UTC))


@pytest.mark.parametrize("price, missing", [("400", []), ("800", [2.0])])
def test_a_recorded_split_is_not_blamed_on_another_one(monkeypatch, price, missing):
    """Splits of 2:1 and 4:1, of which the later one was entered; a share costs 100 today."""
    today = date.today()
    days = pd.date_range(today - timedelta(days=100), today)
    bars = pd.DataFrame({"Close": 100.0, "Stock Splits": 0.0}, index=days)
    bars.iloc[40, 1], bars.iloc[80, 1] = 2.0, 4.0
    monkeypatch.setattr(valuation.market_data, "get_historical_data", lambda *_, **__: bars.copy())
    monkeypatch.setattr(valuation.market_data, "get_live_price", lambda _: {"price": 100.0, "currency": "EUR"})
    trades = [_trade("buy", "10", price, days[10].date()), _trade("split", "4", "0", days[80].date())]
    portfolio = valuation.Portfolio("EUR", [], replay(trades), trades, {}, valuation.CurrencyConverter("EUR"))
    assert [ratio for *_, ratio in valuation.unrecorded_splits(portfolio)] == missing


def test_currencies_without_a_rate_are_named():
    fx = SimpleNamespace(rate=lambda currency, on=None: None if currency == "CHF" else 1.0)
    cash = [SimpleNamespace(currency=c, amount=Decimal(5)) for c in ("CHF", "EUR")]
    portfolio = valuation.Portfolio("EUR", [], replay([]), [], {}, fx, cash)
    assert portfolio.unconverted() == ["CHF"]


# ----- Agents -----

def test_the_better_model_wins_when_one_day_has_most_predictions(monkeypatch):
    """A is better on 9 of 10 days; the day with 200 predictions is the exception."""
    def rows(shares):
        start = datetime(2026, 3, 2, tzinfo=UTC)
        return [SimpleNamespace(horizon="1d", created_at=start + timedelta(days=day), expected_return=None,
                                direction_probabilities={"up": 1.0}, actual_return=1.0 if n < hits else -1.0)
                for day, (hits, count) in enumerate(shares) for n in range(count)]

    answers = {"a": rows([(5, 5), (4, 5)] * 4 + [(4, 5), (60, 200)]),
               "b": rows([(2, 5), (3, 5)] * 4 + [(2, 5), (110, 200)])}
    calls = iter(("a", "b"))
    monkeypatch.setattr("src.agents.ab_testing_agent.predictions_with_outcomes",
                        lambda *args: answers[next(calls)])
    agent = ABTestingAgent.__new__(ABTestingAgent)
    agent.db = None
    result = agent.analyze_ab_test("a", "b")
    assert result["metrics_a"]["accuracy"] < result["metrics_b"]["accuracy"]
    assert result["winner"] == "a" and result["improvement"] < 0


def test_the_usual_beat_of_a_company_is_no_surprise():
    earlier = pd.DataFrame({"reported": [2.10, 2.11, 2.10, 2.09], "estimate": [2.0] * 4})
    usual = SurpriseQuantificationAgent()._usual_surprise(earlier, 2.0)
    assert 0.10 / usual == pytest.approx(0.86, abs=0.01)


def _call(mean, up, down, confidence=0.8):
    return SimpleNamespace(
        model_version="m", predicted_return=mean, confidence=confidence,
        direction_probabilities={"up": up, "down": down, "flat": 1 - up - down},
        expected_return=normal_return_distribution(mean, 2.0, is_percentage=True))


def test_opposite_calls_make_an_ensemble_unsure():
    distribution, confidence, _ = MetaStrategyAgent._aggregate(
        [_call(1.5, 0.7, 0.1), _call(-1.5, 0.1, 0.65)], {"m": 1.0})
    assert confidence == pytest.approx(0.5)  # "up" by a hair
    tied = MetaStrategyAgent._aggregate([_call(1.5, 0.7, 0.1), _call(-1.5, 0.1, 0.7)], {"m": 1.0})
    assert tied[1] == pytest.approx(0.2)  # no direction: the chance of "flat"
    assert distribution["sigma"] == pytest.approx(2.5)
    assert distribution["flat_band"] == pytest.approx(0.44 * 2.0)  # the one the calls were priced with
    assert MetaStrategyAgent._aggregate([_call(1.5, 0.7, 0.1)] * 2, {"m": 1.0})[1] == pytest.approx(0.8)


def test_confidence_of_a_model_is_the_chance_of_being_right():
    """Of the flat outcomes, half are a small rise, which is right for "up"."""
    agent = PredictionAgent.__new__(PredictionAgent)
    agent._horizon_adjusted_confidence = lambda confidence, horizon: confidence
    agent._map_class_probabilities = lambda model, probabilities: {"down": 0.25, "flat": 0.30, "up": 0.45}
    agent.models = {"1d": SimpleNamespace(predict_proba=lambda rows: [[0.25, 0.30, 0.45]])}
    result = agent._predict_with_model({}, SimpleNamespace(get_feature_names=lambda: ["impact_score"]), "1d")
    assert (result["source"], result["confidence"]) == ("model", pytest.approx(0.60))


# ----- Returns over a horizon -----

@pytest.mark.parametrize("zone", ["America/New_York", "Europe/Berlin", "Asia/Tokyo"])
def test_weekend_news_enters_on_monday_everywhere(zone):
    index = pd.DatetimeIndex(pd.bdate_range("2026-02-23", "2026-03-13"), tz=zone)
    bars = normalize_daily_bars(pd.DataFrame({"Close": range(100, 100 + len(index))}, index=index))
    weekend = (datetime(2026, 2, 28, 12, tzinfo=UTC), datetime(2026, 3, 1, 12, tzinfo=UTC))
    results = [forward_return(bars, moment, 1, datetime(2026, 4, 1, tzinfo=UTC)) for moment in weekend]
    assert {result.entry_day for result in results} == {date(2026, 3, 2)}


def test_range_starts_after_the_entry():
    bars = pd.DataFrame({"High": [110.0, 103.0], "Low": [90.0, 99.0], "Close": [100.0, 102.0]})
    assert range_since(bars, 102.5) == (99.0, 103.0)
    assert range_since(bars[:1], 101.0) == (100.0, 101.0)


# ----- Simulation in other currencies -----

def _engine(rates):
    provider = SimpleNamespace(get_live_price=lambda symbol: {"price": rates[symbol]} if symbol in rates else None)
    return TradingSimulationEngine(market_data_provider=provider, performance_service=SimpleNamespace(),
                                   risk_calculator=RiskCalculator())


@pytest.mark.parametrize("quote, usd", [
    ({"price": 3000.0, "currency": "JPY"}, 20.0), ({"price": 250.0, "currency": "GBp"}, 3.125),
    ({"price": 7.0, "currency": "USD"}, 7.0), ({"price": 7.0, "currency": None}, 7.0),
    ({"price": 7.0, "currency": "CHF"}, None), (None, 0.0),
])
def test_prices_are_converted_for_costs_and_limits(quote, usd):
    engine = _engine({"JPYUSD=X": 1 / 150, "GBPUSD=X": 1.25})
    assert engine._price_in_usd(quote) == (None if usd is None else pytest.approx(usd))


def test_exit_levels_are_shown_from_the_price_they_were_set_at():
    from src.gui.helpers.prediction_details.simulation import _build_exit_strategy_section
    stored = SimpleNamespace(
        stop_loss_price=85.5, stop_loss_pct=5.0, stop_loss_type=None, take_profit_price=94.5, take_profit_pct=5.0,
        risk_reward_ratio=1.0, trailing_stop_price=None,
        simulation_metadata={"market_snapshot": {"price": 90.0, "currency": "EUR"}})
    text = str(_build_exit_strategy_section(stored, {"prediction_price": 100.0, "current_price": 91.0}))
    assert "\u20ac90.00" in text and "100.00" not in text and "50.0%" in text


def test_a_share_in_yen_costs_as_much_as_the_same_one_in_dollars():
    """3,000 yen at 150 yen a dollar are 20 dollars."""
    def simulated(price, currency):
        engine = _engine({"JPYUSD=X": 1 / 150})
        engine._find_simulation = lambda *_: None
        engine._get_latest_regime = lambda *_: None
        engine._resolve_actual_return = lambda *_: (None, None)
        quote = {"price": price, "currency": currency, "volume": 20_000, "timestamp": datetime.now(UTC)}
        rates = engine._get_market_snapshot
        engine._get_market_snapshot = lambda symbol: rates(symbol) if symbol.endswith("=X") else quote
        prices = {}
        engine.exit_calculator = SimpleNamespace(calculate_exit_levels=lambda **given: prices.update(given) or {})
        prediction = SimpleNamespace(
            prediction_id="p", entity_id="X", horizon="1d", confidence=0.8, calibrated_confidence=None,
            direction_probabilities={"up": 0.8, "down": 0.2}, expected_return={"mean": 0.03}, timestamp=None,
            created_at=datetime.now(UTC))
        db = SimpleNamespace(add=lambda _: None)
        return engine.simulate_prediction(db, prediction, SimpleNamespace(entity_id="X")), prices

    (yen, levels), (dollars, _) = simulated(3000.0, "JPY"), simulated(20.0, "USD")
    assert yen.transaction_cost_bps == pytest.approx(dollars.transaction_cost_bps)
    assert yen.risk_score == pytest.approx(dollars.risk_score)
    snapshot = yen.simulation_metadata["market_snapshot"]
    assert (snapshot["volume_usd"], snapshot["price"]) == (pytest.approx(400_000), 3000.0)
    assert (levels["entry_price"], levels["price_usd"]) == (3000.0, pytest.approx(20.0))


# ----- Fees, ties and what belongs together -----

def test_the_budget_pays_the_fees_too():
    from src.services.portfolio_advice import Candidate, Limits, Signal, allocate
    candidates = [Candidate(str(n), f"S{n}", False, Signal(str(n), str(n), 0.3, 3.0, 8.0, 3, None)) for n in range(4)]
    orders = allocate(4040, candidates, 100_000, {}, Limits(), OrderRules(fee=10))
    assert len(orders) == 2  # an order is worth its fee from 2,000
    orders = allocate(4040, candidates, 100_000, {}, Limits(), OrderRules(fee=5))
    assert sum(orders.values()) + 5 * len(orders) == pytest.approx(4040) and min(orders.values()) >= 1000


def test_sales_in_a_crisis_raise_the_money_after_fees():
    from src.services.portfolio_advice import Limits
    from src.services.portfolio_crisis import plan_sales
    held = [valuation.Holding(name, name, ("A",), name, "EQUITY", name, 1.0, DAY, 5000.0, 5000.0, "EUR", 5000.0, 0.0)
            for name in ("A", "B")]
    result = plan_sales(held, {}, Limits(position=1.0), OrderRules(fee=5), needed=6000.0)
    assert sum(sale.amount - 5 for sale in result.sales) == pytest.approx(6000) and result.missing == 0
    assert plan_sales(held, {}, Limits(position=1.0), OrderRules(fee=5), needed=10_000.0).missing == pytest.approx(10)


@pytest.mark.parametrize("up, down, flat, expected", [
    (0.4, 0.4, 0.2, "flat"), (0.4, 0.2, 0.4, "flat"), (0.2, 0.4, 0.4, "flat"), (0.5, 0.3, 0.2, "up"),
])
def test_a_tie_is_no_direction(up, down, flat, expected):
    from src.utils.prediction_math import direction_from_probabilities
    assert direction_from_probabilities({"up": up, "down": down, "flat": flat}) == expected


@pytest.mark.parametrize("line, unclear", [
    ("Acme 2 1 234,56", True), ("Acme 12 345,00", False), ("Acme, 7x 11,11", False), ("Acme 10 98,20", False),
])
def test_a_space_within_a_number_is_pointed_out(line, unclear):
    (position,), _ = portfolio_paste.read_positions(line)
    assert position.unclear is unclear


def test_the_trend_of_the_benchmark_needs_a_longer_history():
    from scripts.backtest import TREND_LEAD_DAYS, _covers
    now = datetime(2027, 1, 4, tzinfo=UTC)
    article, first = now - timedelta(days=100), now - timedelta(days=200)
    assert _covers(first, now, article, now) and not _covers(first, now, article, now, TREND_LEAD_DAYS)


# ----- Monitoring and weights of the models -----

def _part(count, accuracy, rmse):
    return {"count": count, "correct": count * accuracy, "squared_error": count * rmse ** 2}


def _degradation(recent, before):
    from src.agents.model_performance_monitor import ModelPerformanceMonitor
    whole = {h: {key: part[key] + recent.get(h, _part(0, 0, 0))[key] for key in part} for h, part in before.items()}
    monitor = ModelPerformanceMonitor(None)
    monitor.calculate_accuracy_metrics = lambda _model, days: {"by_horizon": recent if days == 7 else whole}
    return monitor.detect_model_degradation("m")


def test_more_long_predictions_do_not_look_like_a_worse_model():
    """Over each horizon the model is as good as before; only the mix has changed."""
    before = {"1d": _part(400, 0.55, 2.0), "20d": _part(100, 0.45, 9.0)}
    found = _degradation({"1d": _part(20, 0.55, 2.0), "20d": _part(200, 0.45, 9.0)}, before)
    assert not found["degradation_detected"]
    assert found["rmse_increase"] == pytest.approx(0) and found["accuracy_drop"] == pytest.approx(0)


def test_a_drop_is_measured_against_the_time_before():
    """From 60% to 45%: with the recent ones in the baseline it was 10 points less."""
    found = _degradation({"1d": _part(400, 0.45, 2.0)}, {"1d": _part(200, 0.60, 2.0)})
    assert found["accuracy_drop"] == pytest.approx(0.15) and found["degradation_detected"]


def _weights(monkeypatch, *results):
    from contextlib import nullcontext

    from src.agents import meta_strategy_agent as meta
    rows = [SimpleNamespace(model_version=model, horizon=horizon, expected_return=None,
                            direction_probabilities={"up": 1.0}, actual_return=1.0 if n < hits else -1.0)
            for model, horizon, hits, count in results for n in range(count)]
    monkeypatch.setattr(meta, "SessionLocal", lambda: nullcontext())
    monkeypatch.setattr(meta, "predictions_with_outcomes", lambda *args: rows)
    return MetaStrategyAgent().calculate_model_weights()


def test_one_lucky_hit_does_not_make_the_best_model(monkeypatch):
    weights = _weights(monkeypatch, ("proven", "1d", 120, 200), ("new", "1d", 1, 1))
    assert sum(weights.values()) == pytest.approx(1) and weights["new"] == pytest.approx(0.5, abs=0.01)
    weights = _weights(monkeypatch, ("good", "1d", 130, 200), ("bad", "1d", 80, 200))
    assert weights["good"] > 0.58


def test_models_are_compared_over_the_same_horizons(monkeypatch):
    """B has only long predictions, which both get right less often."""
    weights = _weights(monkeypatch, ("a", "1d", 120, 200), ("a", "20d", 80, 200), ("b", "20d", 80, 200))
    assert weights["a"] == pytest.approx(weights["b"])


def test_articles_without_a_score_are_not_neutral():
    from src.gui.tabs.dashboard_overview import mood_card
    text = str(mood_card({"window": "", "total": 10, "positive": 3, "negative": 2, "unknown": 4,
                          "companies": [], "topics": []}))
    assert "1 neutral" in text and "4 unknown" in text


# ----- Small rests and old imports -----

@pytest.mark.parametrize("value, sold", [(3.0, False), (5000.0, True)])
def test_a_rest_worth_less_than_the_fee_is_not_sold(value, sold):
    from src.services.portfolio_advice import Limits, Signal, advise
    from src.services.portfolio_crisis import plan_sales
    rest = valuation.Holding("A", "A", ("X",), "S", "EQUITY", "A", 1.0, DAY, value, value, "EUR", value, 0.0)
    signals = {"A": Signal("A", "A", -0.9, -3.0, 2.0, 3, None)}
    limits, rules = Limits(position=1.0), OrderRules(fee=5)
    assert bool(plan_sales([rest], signals, limits, rules).sales) is sold
    [advice], _ = advise([rest], signals, [], 10_000.0, limits, rules)
    assert (advice.action == "reduce") is sold


@pytest.mark.parametrize("quoted_in, price, found", [
    ("GBp", "250", True),     # 250 pence stored as 250 pounds
    ("GBp", "2.5", False),
    ("GBP", "250", False),    # quoted in pounds: no pence to mix up
])
def test_pence_stored_as_pounds_are_pointed_out(monkeypatch, quoted_in, price, found):
    today = date.today()
    bars = pd.DataFrame({"Close": 250.0}, index=pd.date_range(today - timedelta(days=60), today))
    monkeypatch.setattr(valuation.market_data, "get_historical_data", lambda *_, **__: bars.copy())
    monkeypatch.setattr(valuation.market_data, "get_live_price", lambda _: {"price": 250.0, "currency": quoted_in})
    trades = [_trade("buy", "10", price, today - timedelta(days=30), "GBP")]
    portfolio = valuation.Portfolio("GBP", [], replay(trades), trades, {}, valuation.CurrencyConverter("GBP"))
    assert valuation.pence_as_pounds(portfolio) == (trades if found else [])


def test_a_running_trade_keeps_its_entry_when_simulated_again():
    """Bought at 100 yesterday. Today's 80 would move the stop loss below a loss already made."""
    opened = datetime.now(UTC) - timedelta(days=1)

    def simulate(price, when, existing=None):
        engine = _engine({})
        engine._find_simulation = lambda *_: None
        engine._get_latest_regime = lambda *_: None
        engine._resolve_actual_return = lambda *_: (None, None)
        engine._past_entry = lambda *_: (False, None)  # the horizon is not over
        engine._get_market_snapshot = lambda _: {
            "price": price, "currency": "USD", "volume": 5_000_000, "timestamp": when, "change_percent": 1.0}
        prediction = SimpleNamespace(
            prediction_id="p", entity_id="X", horizon="1d", confidence=0.8, calibrated_confidence=None,
            direction_probabilities={"up": 0.8, "down": 0.2}, expected_return={"mean": 0.03}, created_at=opened)
        return engine.simulate_prediction(
            SimpleNamespace(add=lambda _: None), prediction, SimpleNamespace(entity_id="X"), existing)

    trade = simulate(100.0, opened)
    trade.created_at = opened
    stop = trade.stop_loss_price
    again = simulate(80.0, datetime.now(UTC), trade)
    assert again.stop_loss_price == pytest.approx(stop) and again.created_at == opened
    snapshot = again.simulation_metadata["market_snapshot"]
    assert snapshot["price"] == 100.0 and datetime.fromisoformat(snapshot["timestamp"]) == opened

    trade.simulation_metadata = {"note": "skipped - invalid/too-small market price"}
    assert simulate(80.0, datetime.now(UTC), trade).simulation_metadata["market_snapshot"]["price"] == 80.0


# ----- What the signals have to beat -----

@pytest.mark.parametrize("rate, always_up, fails", [
    (0.53, 0.55, True),   # right more often than a coin, and still worse than buying everything
    (0.53, 0.40, False),  # prices fell, and the calls saw some of it
    (0.48, 0.40, True), (0.53, None, False),
])
def test_signals_have_to_beat_buying_everything(rate, always_up, fails):
    from src.services.portfolio_advice import signals_fail
    assert signals_fail(500, rate, always_up) is fails
    assert signals_fail(50, rate, always_up) is False


@pytest.mark.parametrize("count, rate, always_up, color, text", [
    (500, 0.53, 0.55, "danger", "buying all of them (55%)"), (500, 0.48, 0.45, "danger", "a coin toss"),
    (500, 0.53, 0.51, "warning", "can be luck"), (5000, 0.56, 0.51, "info", "rules of thumb"),
])
def test_the_note_says_what_the_hit_rate_is_worth(count, rate, always_up, color, text):
    from src.gui.tabs.portfolio.advice import _hit_rate_note
    note = _hit_rate_note(count, rate, always_up)
    assert note.color == color and text in note.children
