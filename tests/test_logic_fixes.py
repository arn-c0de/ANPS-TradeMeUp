"""Regression tests of logic errors found by reading the code."""
import inspect
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import dash
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine, delete, select

from src.agents import entity_mapping_agent
from src.agents.correlation_analysis_agent import CorrelationAnalysisAgent
from src.agents.entity_catalog import normalize_ticker_symbol
from src.agents.entity_mapping_agent import EntityMappingAgent
from src.agents.meta_strategy_agent import MetaStrategyAgent
from src.agents.prediction_agent import PredictionAgent
from src.gui.tabs.calendar.data import _read_news
from src.gui.tabs.portfolio.advice import _advice_reasons
from src.gui.utils.time_format import day_start, local_time
from src.models.analysis import ImpactScore
from src.models.database import SessionLocal, engine
from src.models.entities import Entity, EntityRelationship
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services import market_hours
from src.services.event_calendar import expiry_day
from src.services.market_crisis import is_alarming
from src.services.market_data import MAX_SYMBOL_LENGTH
from src.services.portfolio_csv import form_number, trade_numbers
from src.services.portfolio_ledger import PortfolioInputError
from src.services.prediction_performance_service import PredictionPerformanceService
from src.simulations.trading_simulator import TradingSimulationEngine
from src.strategies.rules.indicators import cci_correction
from src.strategies.statistics import scorecard
from src.utils.news_identity import StoryIndex, StoryText


@pytest.mark.parametrize("ticker", ["AAPL", "RELIANCE.NS", "BAJAJ-AUTO.NS"])
def test_every_accepted_ticker_gets_a_live_performance(ticker):
    assert normalize_ticker_symbol(ticker) == ticker and len(ticker) <= MAX_SYMBOL_LENGTH
    now = datetime.now(UTC)
    days = pd.date_range(end=pd.Timestamp(now).normalize(), periods=40, freq="D")
    bars = pd.DataFrame(dict.fromkeys(("Open", "High", "Low", "Close"), 100.0), index=days)
    service = PredictionPerformanceService()
    service.market_data = SimpleNamespace(
        get_live_price=lambda symbol: {"price": 110.0, "timestamp": now},
        get_historical_data=lambda *args, **kwargs: bars)
    prediction = SimpleNamespace(
        prediction_id="p", created_at=now - timedelta(days=5), horizon="20d", expected_return={"mean": 2.0},
        direction_probabilities={"up": 0.8, "down": 0.1, "flat": 0.1}, confidence=0.7, calibrated_confidence=None)
    result = service.get_prediction_performance(prediction, SimpleNamespace(entity_id=ticker))
    assert result["total_return_pct"] == pytest.approx(10.0)


def test_resimulating_leaves_the_table_to_its_own_callback():
    """It wrote a table with the default amount and without the filters of the user."""
    from src.gui.tabs.simulations.action_callbacks import register_resimulate_callbacks

    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    register_resimulate_callbacks(app)
    written = " ".join([*app.callback_map, *(str(item["output"]) for item in app._callback_list)])
    written += " ".join(str(item["output"]) for item in dash._callback.GLOBAL_CALLBACK_LIST)
    assert "sim-action-result.data" in written
    assert "simulation-table.children" not in written


# ----- Agents -----

def _predictions(*calls):
    return [SimpleNamespace(
        model_version=model, predicted_return=value, confidence=0.6, horizon="1d", entity_id="AAA",
        direction_probabilities={"up": 0.6 if value > 0 else 0.2, "down": 0.2 if value > 0 else 0.6, "flat": 0.2},
        expected_return={"mean": value, "std": 1.0, "unit": "percent"}) for model, value in calls]


@pytest.mark.parametrize("each", [1, 5, 10])
def test_a_model_without_history_counts_like_an_average_one(each):
    """Its weight shrank with the number of predictions."""
    distribution, *_ = MetaStrategyAgent._aggregate(
        _predictions(*[("known", -1.0)] * each, *[("new", 1.0)] * each), {"known": 1.0})
    assert distribution["mean"] == pytest.approx(0.0, abs=1e-9)


class _Yahoo:
    """Knows AAPL and answers as told for other symbols: "empty" or an exception."""
    def __init__(self, answers, works=True):
        self.answers, self.works = answers, works

    def __call__(self, symbol):
        answer = self.answers.get(symbol, "empty")
        if isinstance(answer, Exception):
            raise answer
        known = answer == "known" or (symbol == "AAPL" and self.works)
        return SimpleNamespace(info={"symbol": symbol, "quoteType": "EQUITY", "longName": symbol} if known else {})


@pytest.fixture
def mapper(monkeypatch):
    monkeypatch.setattr(entity_mapping_agent.market_data, "throttle", lambda symbol: None)
    monkeypatch.setattr(EntityMappingAgent, "_verified_symbols", set())
    monkeypatch.setattr(EntityMappingAgent, "_symbol_owners", {})
    agent = EntityMappingAgent()

    def answers(works=True, **symbols):
        monkeypatch.setattr(entity_mapping_agent.yf, "Ticker", _Yahoo(symbols, works))
        return agent
    return answers


def test_a_server_error_does_not_make_a_ticker_unknown(mapper):
    """yfinance returns the same empty answer for both."""
    agent = mapper(works=False)
    assert agent._verify_ticker_online("ZZTOP") is None and agent._transport_failures == 1
    mapper(works=True, GOOD="known")
    assert agent._verify_ticker_online("ZZTOP") is False and agent._verify_ticker_online("GOOD") is True
    mapper(works=False)  # the outage begins in the middle of a batch
    assert agent._verify_ticker_online("SAP.DE") is None


def test_only_failures_in_a_row_switch_the_verification_off(mapper):
    agent = mapper(BADA=TimeoutError(), BADB=TimeoutError(), BADC=TimeoutError(), GOOD="known")
    for symbol in ("BADA", "GOOD", "BADB", "NONEX", "BADC"):
        agent._verified_symbols.clear()
        agent._verify_ticker_online(symbol)
    assert agent._transport_failures == 3 and not agent._market_data_unreachable
    agent._verify_ticker_online("BADA")
    agent._verify_ticker_online("BADB")
    assert agent._market_data_unreachable


@pytest.mark.parametrize("written, stored", [
    ("BF.B", "BF-B"), ("BF-B", "BF-B"), ("BRK.A", "BRK-A"), ("BRK-B", "BRK.B"), ("BRK.B", "BRK.B"), ("SAP.DE", "SAP.DE")])
def test_a_share_class_has_one_spelling(written, stored):
    assert normalize_ticker_symbol(written) == stored


def test_recurring_reports_are_no_reprints_in_a_long_batch():
    now = datetime.now(UTC)
    index = StoryIndex(timedelta(days=2))
    body = "Stocks moved little this week as investors waited for new figures from the large banks and chip makers. " * 3
    for position, (key, days) in enumerate((("old", 7), ("new", 0), ("reprint", -1))):
        index.add(key, (position,), StoryText("Weekly market wrap", body), now - timedelta(days=days))
    assert [index.earlier_report(key) for key in ("old", "new", "reprint")] == [None, None, "new"]


# ----- Strategies -----

def test_holidays_start_in_the_year_the_exchange_introduced_them():
    assert [expiry_day(year, 6) for year in (2015, 2020, 2021)] == [
        date(2015, 6, 19), date(2020, 6, 19), date(2021, 6, 18)]
    new_york = market_hours._new_york
    assert "Juneteenth" not in new_york(2021).values() and new_york(2022)[date(2022, 6, 20)] == "Juneteenth"
    assert date(1997, 1, 20) not in new_york(1997) and date(1998, 1, 19) in new_york(1998)


@pytest.mark.parametrize("part", [slice(None, 300), slice(300, None)])
def test_a_half_without_trades_proves_nothing(part):
    days = pd.bdate_range("2020-01-01", periods=600)
    returns = np.random.default_rng(1).normal(0.01, 0.005, 300)
    card = scorecard(pd.DataFrame({"day": days[part], "gross": returns, "net": returns}), days, 1)
    assert None in card["halves_bps"] and card["verdict"] == "no evidence of an edge"


def test_cci_needs_a_new_correction_for_every_trade():
    repeats = trades = 0
    for seed in range(10):
        rng = np.random.default_rng(seed)
        close = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0005, 0.012, 700))),
                          index=pd.bdate_range("2020-01-01", periods=700))
        bars = pd.DataFrame({"Open": close, "High": close * 1.005, "Low": close * 0.995, "Close": close, "Volume": 1.0})
        typical = (bars["High"] + bars["Low"] + bars["Close"]) / 3
        mean = typical.rolling(20).mean()
        spread = typical.rolling(20).apply(lambda w: np.abs(w - w.mean()).mean(), raw=True)
        fast = (typical - mean) / (0.015 * spread)
        previous = None
        raw = cci_correction.__wrapped__(bars) if hasattr(cci_correction, "__wrapped__") else cci_correction(bars)
        for day in np.flatnonzero(np.asarray(raw) > 0):
            trades += 1
            repeats += previous is not None and fast.iloc[previous:day].min() >= -100
            previous = day
    assert trades > 20 and repeats == 0


# ----- Portfolio and crisis -----

@pytest.mark.parametrize("title, expected", [
    ("Ceasefire ends war in Ukraine", False), ("Peace deal ends war between Iran and Israel", False),
    ("Ceasefire ends, missile attacks resume", True), ("Rail strikes on hold after talks", False),
    ("Rail strikes on Friday hit commuters", False), ("Teachers' strikes on Monday close schools", False),
    ("Strikes on Iran continue", True), ("Israeli strikes on southern Lebanon kill 12", True),
    ("Overnight strikes on energy infrastructure leave Kyiv dark", True),
    ("Ceasefire ends as fighting resumes", True), ("Truce ends and war resumes in Gaza", True),
    ("Peace talks ended as war escalates", True), ("Truce ends three years of war", False)])
def test_strikes_and_the_end_of_a_war(title, expected):
    assert is_alarming(title, None) is expected


def test_pasted_cells_refuse_a_number_with_two_meanings():
    """A thousand shares, typed as 1.000, were stored as one."""
    from src.gui.tabs.portfolio import trade_callbacks

    assert "**trade_numbers(quantity=quantity, price=price)" in inspect.getsource(trade_callbacks)
    with pytest.raises(PortfolioInputError):
        trade_numbers(quantity="1.000", price="5")
    assert trade_numbers(quantity=form_number(Decimal("1.125"))) == {"quantity": "1.1250"}


def test_a_tiny_holding_is_not_kept_because_of_failing_predictions():
    holding = SimpleNamespace(value=3.0, is_fund=False, symbol="AAA", sector=None, quantity=1)
    plan = SimpleNamespace(limits=SimpleNamespace(position=0.1), capital=1000.0, failing=False, unproven=False,
                           doubt="the predictions were recently no better than a coin toss")
    item = SimpleNamespace(holding=holding, signal=SimpleNamespace(score=-0.3), action="hold")
    assert "fee of a sale" in _advice_reasons(item, plan)[0]
    plan.failing = plan.unproven = True
    assert "coin toss" in _advice_reasons(item, plan)[0]


# ----- Queries -----

@pytest.fixture
def stored():
    """Two companies with articles; everything is removed again."""
    run = f"T{uuid.uuid4().hex[:8].upper()}"
    with SessionLocal() as db:
        db.add_all([Entity(entity_id=run + side, entity_type="company", entity_name=run + side) for side in "AB"])
        db.commit()
        yield SimpleNamespace(run=run, db=db)
        db.rollback()
        news = list(db.scalars(select(RawNews.news_id).where(RawNews.source == run)))
        ours = [run + "A", run + "B"]
        db.execute(delete(Prediction).where(Prediction.entity_id.in_(ours)))
        db.execute(delete(EntityRelationship).where(EntityRelationship.entity_from.in_(ours)))
        db.execute(delete(ImpactScore).where(ImpactScore.news_id.in_(news)))
        db.execute(delete(ProcessedNews).where(ProcessedNews.news_id.in_(news)))
        db.execute(delete(RawNews).where(RawNews.news_id.in_(news)))
        db.execute(delete(Entity).where(Entity.entity_id.in_(ours)))
        db.commit()


def _articles(stored, times, impacts):
    ids = [uuid.uuid4() for _ in times]
    stored.db.add_all([RawNews(news_id=i, source=stored.run, title=f"{stored.run} {n}", full_text="Text",
                               url=f"https://example.com/{i}", published_at=at, fetched_at=at)
                       for n, (i, at) in enumerate(zip(ids, times, strict=True))])
    stored.db.flush()
    stored.db.add_all([ProcessedNews(news_id=i, sentiment={"overall": 0.6}) for i in ids])
    stored.db.flush()
    stored.db.add_all([ImpactScore(news_id=i, entity_id=stored.run + "A", impact_score=impact, impact_breakdown={},
                                   created_at=at) for i, at, impact in zip(ids, times, impacts, strict=True)])
    stored.db.commit()
    return ids


def _prediction(entity_id, news_id, horizon="1d"):
    return Prediction(entity_id=entity_id, horizon=horizon, expected_return={"mean": 1.0}, confidence=0.6,
                      direction_probabilities={"up": 0.6, "down": 0.2, "flat": 0.2}, model_version="test", timestamp=datetime.now(UTC),
                      related_news_ids=[str(news_id)], created_at=datetime.now(UTC))


@pytest.mark.requires_database
def test_old_scores_are_found_behind_finished_ones(stored):
    now = datetime.now(UTC)
    ids = _articles(stored, [now - timedelta(minutes=n) for n in range(12)], [0.9] * 12)
    agent = PredictionAgent()
    stored.db.add_all([_prediction(stored.run + "A", i, horizon) for i in ids[:11] for horizon in agent.horizons])
    stored.db.commit()
    assert ids[11] in {impact.news_id for impact in agent._find_impact_without_predictions(stored.db, 2)}


@pytest.mark.requires_database
def test_correlations_of_dropped_companies_expire(stored, monkeypatch):
    a, b = stored.run + "A", stored.run + "B"
    now = datetime.now(UTC)
    stored.db.add_all([EntityRelationship(entity_from=x, entity_to=y, relationship_type=kind, strength=0.8,
                                          created_at=now - timedelta(days=age))
                       for x, y, kind, age in ((a, b, "correlation", 8), (b, a, "correlation", 1), (a, b, "supplier", 30))])
    stored.db.commit()
    agent = CorrelationAnalysisAgent()
    monkeypatch.setattr(agent, "_download_bars", lambda companies: {"OTHER": [1.0]})
    agent.process_batch()
    left = stored.db.execute(select(EntityRelationship.entity_from, EntityRelationship.relationship_type).where(
        EntityRelationship.entity_from.in_([a, b]))).all()
    assert sorted(map(tuple, left)) == [(a, "supplier"), (b, "correlation")]


@pytest.mark.requires_database
def test_the_calendar_shows_five_articles_per_local_day(stored):
    day = date(2026, 3, 10)
    # Around midnight: in most time zones the days of UTC end elsewhere
    times = [day_start(day) + timedelta(hours=hours, minutes=n) for hours in (-2, 0, 12) for n in range(4)]
    _articles(stored, times, [0.9 - n / 100 for n in range(12)])
    utc = create_engine(engine.url, connect_args={"options": "-c timezone=UTC"})  # as in the container
    rows = _read_news(utc, "2026-03-09", "2026-03-10", [stored.run + "A"])
    shown = {}
    for row in rows:
        at = local_time(datetime.fromisoformat(row["published_at"]))
        shown.setdefault(at.date(), []).append(int(row["title"].split()[1]))
    assert shown == {day - timedelta(days=1): [0, 1, 2, 3], day: [4, 5, 6, 7, 8]}


@pytest.mark.requires_database
def test_the_prediction_button_opens_that_of_the_company_shown(stored):
    from src.gui.tabs.statistics import entity_callbacks

    found = {}

    class App:
        def callback(self, *args, **kwargs):
            return lambda function: found.setdefault(function.__name__, function)

        clientside_callback = callback

    ids = _articles(stored, [datetime.now(UTC)], [0.9])
    first, second = _prediction(stored.run + "A", ids[0]), _prediction(stored.run + "B", ids[0])
    first.created_at -= timedelta(hours=1)
    stored.db.add_all([first, second])
    stored.db.commit()
    for name in dir(entity_callbacks):
        if name.startswith("register_dialog"):
            getattr(entity_callbacks, name)(App())
    prop = json.dumps({"index": str(ids[0]), "type": "news-pred-detail-btn"}, separators=(",", ":")) + ".n_clicks"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dash, "callback_context", SimpleNamespace(triggered=[{"prop_id": prop, "value": 1}]))
        answer = found["open_news_prediction_detail"]([1], [], False, True, {"entity_id": stored.run + "B"})
    assert answer[2] == str(second.prediction_id)


# ----- Simulation of a prediction whose horizon is over -----

def _late_simulation(*, horizon_return=None, age=30, currency="USD", history=True, horizon="1d", existing=None,
                     result_so_far=None):
    """Calm prices around 100 until the prediction, wild ones around 200 afterwards, 300 now."""
    now = datetime.now(UTC)
    made_at = (now - timedelta(days=age)).replace(hour=12, minute=0)
    days = pd.date_range(end=pd.Timestamp(now).normalize(), periods=300, freq="D")
    later = days.tz_convert("UTC") > pd.Timestamp(made_at)
    close = np.where(later, 200.0, 100.0)
    swing = np.where(later, 40.0, 1.0)
    bars = pd.DataFrame({"Open": close, "High": close + swing, "Low": close - swing, "Close": close,
                         "Volume": np.where(later, 9e9, 1e6)}, index=days)
    rates = pd.DataFrame({"Close": np.where(later, 0.02, 0.01)}, index=days)
    sim = TradingSimulationEngine()
    asked = []
    sim._find_simulation = lambda *_: None
    sim._get_latest_regime = lambda db, as_of=None: asked.append(as_of)
    sim._resolve_actual_return = lambda *_: (
        ({"horizon_ended": True}, horizon_return) if horizon_return is not None else (None, result_so_far))
    sim._horizon_is_traded = lambda *_: True
    sim._market_cache = {}
    sim.market_data_provider = SimpleNamespace(
        get_live_price=lambda symbol: {"price": 300.0, "currency": currency, "volume": 5e9, "timestamp": now},
        get_historical_data=lambda symbol, **_: (rates if "=X" in symbol else bars).copy() if history else None)
    prediction = SimpleNamespace(
        prediction_id=uuid.uuid4(), entity_id="AAA", horizon=horizon, confidence=0.8, calibrated_confidence=None,
        direction_probabilities={"up": 0.8, "down": 0.1, "flat": 0.1}, expected_return={"mean": 3.0, "unit": "percent"},
        timestamp=made_at, created_at=made_at)
    db = SimpleNamespace(add=lambda _: None, flush=lambda: None)
    result = sim.simulate_prediction(db, prediction, SimpleNamespace(entity_id="AAA"), existing)
    return SimpleNamespace(result=result, asked=asked, made_at=made_at)


@pytest.mark.parametrize("horizon_return", [1.0, None])  # None: over, but the result is not stored yet
def test_an_ended_prediction_is_entered_at_the_price_of_its_time(horizon_return):
    late = _late_simulation(horizon_return=horizon_return)
    shown = late.result.simulation_metadata["market_snapshot"]
    assert shown["price"] == 100.0 and shown["volume"] == pytest.approx(1e6)
    assert timedelta(0) <= datetime.fromisoformat(shown["timestamp"]) - late.made_at < timedelta(days=1)
    assert 90 < late.result.stop_loss_price < 100 < late.result.take_profit_price < 110  # the calm time before
    assert late.asked == [late.made_at]


def test_an_ended_prediction_uses_the_exchange_rate_of_its_time():
    shown = _late_simulation(horizon_return=1.0, currency="JPY").result.simulation_metadata["market_snapshot"]
    assert shown["price_usd"] == pytest.approx(1.0)


@pytest.mark.parametrize("horizon_return", [1.0, None])
def test_an_ended_prediction_without_old_prices_is_not_simulated(horizon_return):
    assert _late_simulation(horizon_return=horizon_return, history=False).result is None


def test_an_ended_trade_is_not_worked_out_again_from_the_market_of_today():
    trade = _late_simulation().result
    trade.created_at = datetime.now(UTC)
    levels = trade.stop_loss_price, trade.take_profit_price, trade.simulation_metadata
    again = _late_simulation(existing=trade, result_so_far=4.0).result
    assert (again.stop_loss_price, again.take_profit_price, again.simulation_metadata) == levels
    assert again.actual_return_pct == 4.0


def test_a_running_prediction_still_opens_at_the_live_price():
    late = _late_simulation(age=3, horizon="20d")
    assert late.result.simulation_metadata["market_snapshot"]["price"] == 300.0 and late.asked == [None]
