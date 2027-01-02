"""Regression tests: statistics per entity, dates after midnight, monthly strategies, training data, price cache."""
import threading
import uuid
from datetime import UTC, date, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import delete, select

from src.gui.tabs import strategies as strategies_tab
from src.gui.tabs.predictions.table import _performance_cells
from src.gui.tabs.statistics import charts, utils
from src.gui.tabs.statistics.entities import get_top_entities_list
from src.gui.tabs.statistics.entity_details import get_entity_full_details
from src.gui.tabs.statistics.sentiment import _query_entity_sentiment_stats
from src.gui.tabs.statistics.stocks import get_index_trends, get_stock_predictions_detail
from src.ml.fundamental_signals import _as_filed
from src.models.database import SessionLocal, engine
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services import backtest_jobs as jobs
from src.strategies import comparison, outlook
from src.strategies.rules import RULES

market = import_module("src.services.market_data")  # the package has an instance of the same name
NOW = datetime.now(UTC)


# ----- Statistics -----

@pytest.fixture
def namesakes():
    """Two companies with one name: the first with good news, the second with bad news. Removed again."""
    run = f"T{uuid.uuid4().hex[:8].upper()}"
    ids, news = [f"{run}A", f"{run}B"], []
    with SessionLocal() as db:
        db.add_all([Entity(entity_id=key, entity_type="company", entity_name=run) for key in ids])
        db.flush()
        for key, mood in ((ids[0], 0.9), (ids[1], -0.9), (ids[1], -0.9)):
            news.append(uuid.uuid4())
            db.add(RawNews(news_id=news[-1], source=run, title=run, full_text="text", url=f"http://test/{news[-1]}",
                           content_hash=news[-1].hex, published_at=NOW, fetched_at=NOW))
            db.flush()
            db.add(ProcessedNews(news_id=news[-1], event_type="other", sentiment={"overall": mood}))
            db.add(NewsEntityMapping(news_id=news[-1], entity_id=key, exposure_type="direct", confidence=1.0))
        db.commit()
    yield SimpleNamespace(name=run, ids=ids)
    with SessionLocal() as db:
        db.execute(delete(PredictionOutcome).where(PredictionOutcome.prediction_id.in_(
            select(Prediction.prediction_id).where(Prediction.entity_id.in_(ids)))))
        db.execute(delete(Prediction).where(Prediction.entity_id.in_(ids)))
        for model in (NewsEntityMapping, ProcessedNews, RawNews):
            db.execute(delete(model).where(model.news_id.in_(news)))
        db.execute(delete(Entity).where(Entity.entity_id.in_(ids)))
        db.commit()


@pytest.mark.requires_database
def test_companies_with_one_name_stay_apart(namesakes):
    first, second = namesakes.ids
    with SessionLocal() as db:
        stats = _query_entity_sentiment_stats(db, None, None)
    assert (stats[first]["avg"], stats[first]["total"]) == (0.9, 1)
    assert (stats[second]["avg"], stats[second]["total"]) == (-0.9, 2)
    assert second in str(get_entity_full_details(engine, second)[0])
    assert f"'index': '{second}'" in str(get_top_entities_list(engine))
    shown = {row["entity"] for row in charts._average_sentiment_per_entity({key: stats[key] for key in namesakes.ids})}
    assert shown == {f"{namesakes.name} ({first})", f"{namesakes.name} ({second})"}


@pytest.mark.requires_database
def test_the_dialog_of_a_stock_finds_older_results(namesakes, monkeypatch):
    from src.gui.helpers.prediction_details import performance

    monkeypatch.setattr(performance, "_format_saved_performance", lambda *args, **kwargs: {"total_return_pct": 4.5})
    symbol = namesakes.ids[0]
    with SessionLocal() as db:
        made = [Prediction(entity_id=symbol, timestamp=NOW, created_at=NOW - timedelta(days=day), horizon="1d", confidence=0.7,
                           model_version="test", direction_probabilities={"up": 1.0}, expected_return={"mean": 1.0})
                for day in range(7)]
        db.add_all(made)
        db.flush()
        db.add(PredictionOutcome(prediction_id=made[-1].prediction_id, actual_return=4.5, evaluation_timestamp=NOW))
        db.commit()
    monkeypatch.setattr("src.gui.tabs.statistics.stocks._load_index_constituents",
                        lambda: {"Demo": {"index_symbol": "^DEMO", "top_stocks": [symbol]}})
    monkeypatch.setattr("src.gui.tabs.statistics.stocks._index_monthly_trend", lambda *args: 1.0)
    monkeypatch.setattr(market.market_data, "warm_up", lambda *args, **kwargs: None)
    assert f"{symbol} (7)" in str(get_index_trends(engine))
    title, body = get_stock_predictions_detail(engine, symbol)
    assert title == f"{symbol} - 7 Predictions" and "+4.5" in str(body)


@pytest.mark.parametrize("shown, active, moved", [
    (("2027-01-01", "2027-01-08"), "7d", ("2027-01-02", "2027-01-09")),
    (("2027-01-07", "2027-01-08"), "24h", ("2027-01-08", "2027-01-09")),
    (("2027-01-08", "2027-01-08"), "1h", ("2027-01-08", "2027-01-09")),
    (("2027-01-02", "2027-01-09"), "7d", None),  # of today
    (("2026-11-01", "2026-12-24"), "7d", None),  # just picked by hand
    (("2027-01-01", "2027-01-08"), None, None), ((None, None), "all", None)])
def test_a_quick_filter_moves_on_after_midnight(shown, active, moved, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 9, 0, 1)

    monkeypatch.setattr(utils, "datetime", Clock)
    assert utils._range_after_midnight(*shown, active) == moved
    if moved:
        assert utils._filter_after_date_change(*moved, active) == active


def test_an_ended_prediction_shows_its_final_result():
    outcome = SimpleNamespace(actual_return=-4.0, direction_correct=False, evaluation_timestamp=NOW,
                              horizon_return=3.0, horizon_correct=True)
    performance, result = map(str, _performance_cells(SimpleNamespace(prediction_id=1, outcome=[outcome])))
    assert "+3.00%" in performance and "circle-check" in result
    outcome.horizon_return = outcome.horizon_correct = None
    performance, result = map(str, _performance_cells(SimpleNamespace(prediction_id=1, outcome=[outcome])))
    assert "-4.00%" in performance and "circle-x" in result


# ----- Strategies -----

def test_periodic_rules_trade_in_every_period():
    days = outlook.sessions(date(2022, 1, 1), date(2026, 12, 31))
    steps = np.random.default_rng(3).normal(0.0003, 0.01, (len(days), 15)).cumsum(axis=0)
    stocks = {f"S{i}": pd.DataFrame(dict.fromkeys(("Open", "High", "Low", "Close"), 100 * np.exp(steps[:, i])) | {"Volume": 1e6},
                                    index=days) for i in range(15)}
    for name in ("time_series_momentum_12_month", "low_volatility_portfolio", "weekly_short_term_reversal"):
        rule = RULES[name]
        signals = rule.by_entry_day(stocks, days)
        flat = pd.DataFrame(0.0, index=days, columns=signals.columns)
        made = comparison._trades(signals, flat, np.zeros(len(days)), rule.hold, 0.0)
        assert len(made) == int((signals != 0).to_numpy().sum()), name
    fund = RULES["sell_in_may"].by_entry_day({"SPY": stocks["S0"]}, days)
    zero = pd.DataFrame(0.0, index=days, columns=fund.columns)
    assert len(comparison._trades(fund, zero, np.zeros(len(days)), RULES["sell_in_may"].hold, 0.0)) == int((fund != 0).to_numpy().sum())


def test_sell_in_may_stays_one_window():
    windows = [window for window in outlook.windows(date(2020, 1, 1), date(2030, 12, 31)) if window.strategy_id == "sell_in_may"]
    assert all(window.buy.month == 10 and window.sell.month == 4 for window in windows) and len(windows) >= 10


def test_no_pivot_signal_for_the_levels_of_a_past_month():
    days = outlook.sessions(date(2024, 1, 1), date(2026, 12, 31))
    close = 100 + np.random.default_rng(5).normal(0, 1.5, len(days)).cumsum() * 0.3
    bars = pd.DataFrame({"Open": close, "High": close + 1, "Low": close - 1, "Close": close, "Volume": 1e6}, index=days)
    found = days[RULES["monthly_floor_pivot_reclaim"].signal(bars).to_numpy() != 0]
    last_of_month = days[:-1][days[:-1].month != days[1:].month]
    assert len(found) > 10 and not set(found) & set(last_of_month)


def test_old_strategy_tests_are_marked(monkeypatch):
    job = {"kind": jobs.STRATEGIES, "calculation": jobs.CALCULATION_VERSION - 1, "result": {
        "horizon": "5d", "news": {}, "alone": {"rows": {"x": {"verdict": "better"}}}}}
    monkeypatch.setattr(strategies_tab.jobs, "finished_tests", lambda *args, **kwargs: [job])
    assert strategies_tab.latest_results()["x"]["alone"]["outdated"] is True
    job["calculation"] = jobs.CALCULATION_VERSION
    assert strategies_tab.latest_results()["x"]["alone"]["outdated"] is False


# ----- Company reports and prices -----

def test_revenue_under_two_names_is_not_lost():
    def fact(start, end, value, filed):
        return {"start": start, "end": end, "val": value, "filed": filed, "form": "10-Q"}

    quarter = fact("2018-01-01", "2018-03-31", 120, "2018-05-01")
    old = [fact("2017-01-01", "2017-12-31", 440, "2018-02-01"), fact("2017-01-01", "2017-03-31", 100, "2017-05-01"), quarter]
    facts = {"us-gaap": {"New": {"units": {"USD": [quarter]}}, "Old": {"units": {"USD": old}}}}
    assert _as_filed(facts, ("New", "Old"), "flow").iloc[-1] == 460


def test_parallel_downloads_fill_the_price_cache(monkeypatch):
    monkeypatch.setattr(market, "HISTORICAL_CACHE_MAX_ENTRIES", 8)
    provider, failures = market.MarketDataProvider(), []
    frame = pd.DataFrame({"Close": [1.0]})

    def store(worker):
        try:
            for number in range(300):
                provider._store_history((f"{worker}-{number}", "1y", "1d"), frame)
        except Exception as error:
            failures.append(error)

    threads = [threading.Thread(target=store, args=(worker,)) for worker in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures and len(provider._historical_cache) == 8


def test_a_failed_download_of_reports_is_not_loaded(monkeypatch):
    answers = [RuntimeError("Too Many Requests"), None]

    def ticker(_symbol):
        answer = answers.pop(0)
        if answer:
            raise answer
        return SimpleNamespace(get_earnings_dates=lambda limit: None)

    provider = market.MarketDataProvider()
    monkeypatch.setattr(market.yf, "Ticker", ticker)
    monkeypatch.setattr(provider, "_renew", lambda *args: None)
    monkeypatch.setattr(provider, "_rate_limit", lambda *args: None)
    provider._load_earnings("A")
    assert provider.known_earnings("A") == (None, False)
    provider._earnings_cache["A"] = (0.0, None)
    provider._load_earnings("A")
    assert provider.known_earnings("A") == (None, True)  # a fund has no reports
