"""The replay of past news must use the live algorithms and know nothing of the future."""
import json
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.engine import make_url

from src.models.data_quality import DataQualityScore
from src.models.database import SessionLocal, normalize_database_url
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import MarketData
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services import backtest

ROOT = Path(__file__).resolve().parents[1]
START = datetime(2026, 3, 2, tzinfo=UTC)  # a Monday


def sample(day=0, sentiment=0.8, realised=0.02, market=0.0, entity="AAA", confidence=0.95, hour=15):
    """An article on ``day`` with the same outcome for every horizon."""
    published = START + timedelta(days=day, hours=hour)
    news_id = uuid.uuid4()
    return backtest.Sample(
        rows=backtest._Rows(
            RawNews(news_id=news_id, source="Reuters", title="t", published_at=published),
            ProcessedNews(news_id=news_id, event_type="earnings", confidence=0.9,
                          sentiment={"overall": sentiment, "confidence": 0.9}),
            Entity(entity_id=entity, entity_type="company", entity_name=entity)),
        mapping=NewsEntityMapping(news_id=news_id, entity_id=entity, exposure_type="direct",
                                  confidence=confidence, sentiment=sentiment),
        surprise_factor=1.0, regime={},
        features={"sentiment_overall": sentiment, "daily_volatility": 0.02},
        as_of=published,
        outcomes={h: SimpleNamespace(realised=realised, market=market,
                                     resolved_at=published + timedelta(days=sessions * 2),
                                     day=published.date().isoformat())
                  for h, sessions in backtest.HORIZON_SESSIONS.items()},
    )


def test_defaults_are_the_values_of_the_live_agents():
    from src.agents.impact_scoring_agent import ImpactScoringAgent
    from src.agents.prediction_agent import PredictionAgent

    values = backtest.default_parameters()
    assert values["weight.news_importance"] == ImpactScoringAgent.WEIGHTS["news_importance"]
    assert values["sentiment_tilt"] == PredictionAgent.SENTIMENT_TILT_WEIGHT
    assert all(low <= values[name] <= high
               for name, (*_, low, high) in backtest.PARAMETERS.items())


def test_changed_parameters_stay_in_the_replay():
    before = backtest.default_parameters()
    assert len(backtest.replay([sample()])) == 3
    assert backtest.replay([sample()], {"threshold": 1.0}) == []
    assert backtest.replay([sample()], {"exposure.direct": 0.1}) == []
    flipped = backtest.replay([sample()], {"sentiment_tilt": -0.7})
    assert {trade.sign for trade in flipped} == {-1}
    assert backtest.default_parameters() == before


def test_neutral_and_repeated_articles_make_no_trade():
    assert backtest.replay([sample(sentiment=0.0)]) == []
    twice = backtest.replay([sample(hour=14), sample(hour=16, sentiment=-0.8)])
    assert [(t.horizon, t.sign) for t in twice] == [("1d", 1), ("5d", 1), ("20d", 1)]


def test_the_result_counts_what_exceeds_the_market_after_costs():
    days = [sample(day=n, realised=0.03, market=0.01) for n in range(30)]
    crowd = [sample(day=n, realised=0.03, market=0.01, entity=f"T{k}") for n in range(30) for k in range(3)]
    card = backtest.summarize(backtest.replay(days + crowd), cost_bps=20)["1d"]
    assert (card["trades"], card["days"]) == (120, 30)
    assert (card["gross_bps"], card["net_bps"]) == (300.0, 180.0)
    assert card["hit_rate"] == card["always_up"] == 1.0
    assert card["verdict"] == "better than the market"
    assert backtest.summarize(backtest.replay(days[:5]))["1d"]["verdict"] == "too little data"


def test_rising_prices_alone_are_no_edge():
    crowd = [sample(day=n, realised=0.01, market=0.01, entity=f"T{k}") for n in range(30) for k in range(4)]
    card = backtest.summarize(backtest.replay(crowd))["1d"]
    assert card["hit_rate"] == 1.0
    assert card["verdict"] == "worse than the market"  # by the costs


@pytest.mark.parametrize("horizon", ["1d", "5d", "20d"])
def test_luck_seldom_looks_like_an_edge(monkeypatch, horizon):
    """Prices without any edge, 80 days of calls whose returns overlap. A 95% range may miss zero now and then."""
    import numpy as np

    monkeypatch.setattr(backtest, "BOOTSTRAP_ROUNDS", 200)
    sessions, days, false_verdicts = backtest.HORIZON_SESSIONS[horizon], 80, 0
    for seed in range(60):
        steps = np.random.default_rng(seed).normal(0, 100, days + sessions)
        price = np.concatenate([[0.0], steps.cumsum()])
        low, high = backtest._interval(
            {f"{day:03}": [price[day + sessions] - price[day]] for day in range(days)}, horizon)
        false_verdicts += low > 0 or high < 0
    assert false_verdicts <= 12  # of 60; single days gave 30 and more over 20 sessions


def test_overlapping_returns_need_more_days_for_a_verdict():
    assert [backtest.days_needed(horizon) for horizon in ("1d", "5d", "20d")] == [20, 20, 80]
    crowd = [sample(day=n, realised=0.03, market=0.01, entity=f"T{k}") for n in range(30) for k in range(4)]
    cards = backtest.summarize(backtest.replay(crowd))
    assert cards["5d"]["verdict"] == "better than the market"
    assert cards["20d"]["verdict"] == "too little data"


def test_tuning_ignores_trades_that_reach_into_the_holdout():
    samples = [sample(day=n, entity=f"T{n}") for n in range(20)]
    border = START + timedelta(days=12)
    result = backtest.tune(samples, {"threshold": [0.4, 1.0]}, "5d", border)
    assert result["combinations"] == 2
    assert result["results"][0]["parameters"] == {"threshold": 0.4}
    assert result["results"][0]["trades"] == 2  # a 5d trade ends ten days later


def test_luck_on_few_trades_is_not_recommended():
    lucky = [sample(day=n, realised=0.5, entity=f"L{n}") for n in range(3)]
    border = START + timedelta(days=300)
    result = backtest.tune(lucky, {"threshold": [0.4, 0.5]}, "1d", border)
    assert result["recommended"] is None

    # Good news pays, bad news with an uncertain mapping does not
    mixed = [sample(day=n, entity=f"{kind}{k}", sentiment=s, realised=0.02, confidence=c)
             for n in range(60) for k in range(3) for kind, s, c in (("G", 0.8, 0.95), ("B", -0.8, 0.7))]
    result = backtest.tune(mixed, {"threshold": [0.4, 0.55, 1.0]}, "1d", border)
    assert result["recommended"] == {"threshold": 0.55}
    assert result["results"][-1]["parameters"] == {"threshold": 1.0}


@pytest.mark.parametrize("item", ["nope=1", "threshold", "threshold=x", "threshold=2", "threshold=nan"])
def test_bad_parameters_are_refused(item):
    with pytest.raises(ValueError):
        backtest.parse_parameter(item)


def test_a_grid_cannot_grow_without_bounds():
    assert len(backtest.expand_grid({"a": [1, 2], "b": [1, 2, 3]})) == 6
    with pytest.raises(ValueError):
        backtest.expand_grid({name: list(range(10)) for name in "abc"})


def test_the_regime_comes_from_earlier_closes_only():
    index = pd.date_range("2025-01-01", periods=400, freq="D")
    closes = [100.0] * 399 + [10.0]  # the crash happens on the last day
    bars = {"SPY": pd.DataFrame({"Close": closes}, index=index),
            "^VIX": pd.DataFrame({"Close": [15.0] * 399 + [80.0]}, index=index)}
    last_day = index[-1].to_pydatetime().replace(tzinfo=UTC)
    calm = backtest._regime_at(bars, last_day + timedelta(hours=12))
    crash = backtest._regime_at(bars, last_day + timedelta(days=1, hours=1))
    assert calm["volatility"] != "high" and "bear" not in calm["trend"]
    assert crash["volatility"] == "high" and "bear" in crash["trend"]


@pytest.fixture
def stored_article():
    run = uuid.uuid4().hex[:8].upper()
    news_id = uuid.uuid4()
    published = START + timedelta(hours=15)
    days = pd.bdate_range(START - timedelta(days=90), START + timedelta(days=60), tz="UTC")
    with SessionLocal() as db:
        db.execute(delete(MarketData).where(MarketData.ticker == "SPY"))
        db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
        db.add(RawNews(news_id=news_id, source="Reuters", title=run, full_text="x", url=f"http://test/{run}",
                       content_hash=news_id.hex, published_at=published, fetched_at=datetime.now(UTC)))
        db.flush()
        db.add(ProcessedNews(news_id=news_id, event_type="earnings", confidence=0.9,
                             sentiment={"overall": 0.8, "confidence": 0.9}))
        db.add(NewsEntityMapping(news_id=news_id, entity_id=run, exposure_type="direct", confidence=0.9))
        for number, day in enumerate(days):
            db.add(MarketData(ticker=run, timestamp=day, close=100.0 + number))
            db.add(MarketData(ticker="SPY", timestamp=day, close=100.0))
        db.commit()
    yield SimpleNamespace(run=run, news_id=news_id, days=days, published=published)
    with SessionLocal() as db:
        db.execute(delete(MarketData).where(MarketData.ticker.in_([run, "SPY"])))
        for model in (NewsEntityMapping, ProcessedNews, RawNews):
            db.execute(delete(model).where(model.news_id == news_id))
        db.execute(delete(Entity).where(Entity.entity_id == run))
        db.commit()


@pytest.mark.requires_database
def test_stored_articles_meet_the_prices_that_followed(stored_article):
    from src.utils.news_timing import PUBLICATION_PRECISION

    window = (START, START + timedelta(days=1))
    with SessionLocal() as db:
        samples, _ = backtest.load_samples(db, *window)
        found = next(s for s in samples if s.mapping.entity_id == stored_article.run)
        entry = list(stored_article.days).index(pd.Timestamp(START))
        assert found.outcomes["1d"].realised == pytest.approx(1 / (100 + entry))
        assert found.outcomes["20d"].market == 0.0
        assert found.features["daily_volatility"] > 0

        assert [s.as_of for s in samples] == sorted(s.as_of for s in samples)

        # Ten days later only the one and five day horizons had ended
        early, _ = backtest.load_samples(db, *window, now=START + timedelta(days=10))
        found = next(s for s in early if s.mapping.entity_id == stored_article.run)
        assert set(found.outcomes) == {"1d", "5d"}

        exact, excluded = backtest.load_samples(db, *window, exact_time=True)
        assert all(s.mapping.entity_id != stored_article.run for s in exact)
        assert excluded["publication time unavailable"] >= 1
        article = db.get(RawNews, stored_article.news_id)
        article.metadata_ = {PUBLICATION_PRECISION: "timestamp"}
        db.flush()
        exact, _ = backtest.load_samples(db, *window, exact_time=True)
        found = next(s for s in exact if s.mapping.entity_id == stored_article.run)
        assert found.publication_precision == "timestamp"


def run_cli(*args, **env):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "backtest.py"), *args], cwd=ROOT, timeout=60,
        env={**os.environ, **env}, capture_output=True, text=True)


def test_wrong_usage_is_told_apart_from_a_failure():
    assert run_cli("run", "--from", "yesterday").returncode == 2
    listed = run_cli("params", "--json")
    assert listed.returncode == 0
    assert json.loads(listed.stdout)["threshold"]["max"] == 1.0


@pytest.mark.requires_database
def test_the_cli_fills_its_own_database_and_leaves_the_live_one_alone(stored_article):
    with SessionLocal() as db:
        url = make_url(normalize_database_url(db.get_bind().url.render_as_string(hide_password=False)))
        entities = select(NewsEntityMapping.mapping_id).where(
            NewsEntityMapping.news_id == stored_article.news_id)
        before = list(db.scalars(entities))
    target = url.set(database=f"{url.database}_backtest")
    env = {"DATABASE_URL": url.render_as_string(hide_password=False).replace("+psycopg", ""),
           "POSTGRES_HOST": ""}
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        exists = connection.scalar(text("select 1 from pg_database where datname = :n"), {"n": target.database})
    if exists:
        # The one of the user, whose analyses were paid for: this test ends with a DROP DATABASE
        admin.dispose()
        pytest.skip(f"{target.database} exists already and must not be touched")
    reprint, old, old_reprint = articles = [uuid.uuid4() for _ in range(3)]  # the second is from before the window
    try:
        assert run_cli("status", **env).returncode == 2  # nothing there yet
        created = run_cli("init", "--json", **env)
        assert created.returncode == 0, created.stderr
        assert json.loads(created.stdout) == {"database": target.database, "created": True}

        window = ("import", "--from", "2026-03-02", "--to", "2026-03-03", "--json")
        first, second = run_cli(*window, **env), run_cli(*window, **env)
        assert json.loads(first.stdout)["copied"]["raw_news"] >= 1, first.stderr
        assert set(json.loads(second.stdout)["copied"].values()) == {0}
        # Companies of finished analyses are mapped without a language model
        engine = create_engine(target)
        with engine.begin() as connection:
            connection.execute(text("delete from news_entity_mapping"))
            connection.execute(text(
                "update processed_news set llm_metadata = '{\"entities\": [{\"text\": \"Apple\", "
                "\"type\": \"company\", \"ticker\": \"AAPL\", \"confidence\": 0.9}]}'::jsonb where news_id = :n"),
                {"n": stored_article.news_id})
        engine.dispose()
        mapped = run_cli("analyze", "--stored-only", "--json", **env)
        assert mapped.returncode == 0 and json.loads(mapped.stdout)["mapped"] == 1, mapped.stderr
        # Articles without prices are an answer, not a crash
        assert run_cli("run", **env).returncode == 2

        engine = create_engine(target)
        with engine.begin() as connection:
            assert connection.scalar(
                text("select count(*) from raw_news where news_id = :n"), {"n": stored_article.news_id}) == 1
            # The same article under another id, as after a fetch of its headline
            other = uuid.uuid4()
            for table in ("news_entity_mapping", "processed_news", "data_quality_scores"):
                connection.execute(text(f"delete from {table} where news_id = :n"), {"n": stored_article.news_id})
            connection.execute(text("update raw_news set news_id = :o where news_id = :n"),
                               {"o": other, "n": stored_article.news_id})
        with SessionLocal() as db:
            for news_id, days in ((reprint, 0), (old, 9), (old_reprint, 0)):
                db.add(RawNews(news_id=news_id, source="Reuters", title="reprint", full_text="x",
                               url=f"http://test/{news_id}", content_hash=news_id.hex,
                               published_at=stored_article.published - timedelta(days=days),
                               fetched_at=datetime.now(UTC)))
            db.flush()
            for news_id, original in ((reprint, stored_article.news_id), (old_reprint, old)):
                db.add(DataQualityScore(news_id=news_id, quality_score=0.9, validation_flags={},
                                        duplicate_of=original))
            db.commit()
        third = run_cli(*window, **env)
        assert third.returncode == 0, third.stderr
        result = json.loads(third.stdout)
        assert result["known_under_another_id"] == 1
        assert result["copied"]["raw_news"] == result["copied"]["data_quality_scores"] == 2
        assert result["copied"]["processed_news"] == result["copied"]["news_entity_mapping"] == 0
        with engine.connect() as connection:
            originals = dict(connection.execute(
                text("select news_id, duplicate_of from data_quality_scores")).tuples().all())
            assert (originals[reprint], originals[old_reprint]) == (other, None)
        engine.dispose()
        with SessionLocal() as db:
            assert list(db.scalars(entities)) == before
    finally:
        with SessionLocal() as db:
            db.execute(delete(DataQualityScore).where(DataQualityScore.news_id.in_(articles)))
            db.execute(delete(RawNews).where(RawNews.news_id.in_(articles)))
            db.commit()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{target.database}" WITH (FORCE)'))
        admin.dispose()


@pytest.mark.requires_database
def test_the_budget_is_spread_over_the_days(stored_article):
    from scripts.backtest import _evenly_over_days

    def article(day, number):
        return SimpleNamespace(news_id=f"{number:04d}", published_at=START + timedelta(days=day, hours=12))

    # The first day has an analysis already, the others none
    crowd = [article(0, n) for n in range(5)] + [article(1, 10), article(1, 11), article(2, 20)]
    with SessionLocal() as db:
        days = [(a.published_at - START).days for a in _evenly_over_days(db, crowd)]
        assert days[:2] == [1, 2] and sorted(days[2:4]) == [0, 1]
        later = _evenly_over_days(db, crowd, START + timedelta(days=1), START + timedelta(days=2))
        assert {(a.published_at - START).days for a in later} == {1}


def test_current_prices_are_not_downloaded_again():
    from scripts.backtest import _covers

    now = datetime(2026, 12, 7, 12, tzinfo=UTC)  # a Monday
    article, early = now - timedelta(days=60), now - timedelta(days=400)
    assert _covers(early, now - timedelta(days=3), article, now)  # bar of Friday
    assert not _covers(early, now - timedelta(days=10), article, now)
    assert not _covers(now - timedelta(days=50), now - timedelta(days=3), article, now)


def test_an_article_without_a_time_counts_from_the_end_of_its_day():
    def known(source, *moment):
        return backtest.known_at(RawNews(source=source, title="t", published_at=datetime(*moment, tzinfo=UTC)))

    search = "Reuters Business (via Google News)"
    assert known(search, 2026, 11, 10, 8) == datetime(2026, 11, 11, 8, tzinfo=UTC)
    assert known(search, 2026, 11, 1, 7) == datetime(2026, 11, 2, 8, tzinfo=UTC)  # the clock changes that day
    assert known(search, 2026, 11, 10, 8, 1) == datetime(2026, 11, 10, 8, 1, tzinfo=UTC)
    assert known("Federal Reserve", 2026, 11, 10, 8) == datetime(2026, 11, 10, 8, tzinfo=UTC)


@pytest.mark.parametrize(("precision", "hours"), [
    (None, 0), ("timestamp", 0), ("date", 3), ("updated", 3), ("observed", 3), ("unknown", 3),
])
def test_backtest_uses_observation_time_for_explicitly_imprecise_news(precision, hours):
    from src.utils.news_timing import PUBLICATION_PRECISION

    article = RawNews(source="Reuters", published_at=START, fetched_at=START + timedelta(hours=3),
                      metadata_={PUBLICATION_PRECISION: precision} if precision is not None else {})
    assert backtest.timing_of(article) == (precision or "unknown")
    assert backtest.known_at(article) == START + timedelta(hours=hours)


def test_observation_at_google_midnight_keeps_its_recorded_precision():
    from src.utils.news_timing import PUBLICATION_PRECISION

    midnight = datetime(2026, 11, 10, 8, tzinfo=UTC)
    article = RawNews(source="Reuters (via Google News)", published_at=midnight, fetched_at=midnight,
                      metadata_={PUBLICATION_PRECISION: "observed"})
    assert backtest.timing_of(article) == "observed"
    assert backtest.known_at(article) == midnight


def test_news_of_a_weekend_is_one_trade():
    """All of it would be bought at the close of Monday."""
    samples = [sample(day=n) for n in range(3)]
    for item in samples:
        for outcome in item.outcomes.values():
            outcome.day = "2026-03-09"
    trades = [trade for trade in backtest.replay(samples) if trade.horizon == "1d"]
    assert [trade.day for trade in trades] == ["2026-03-09"]


def test_running_bars_of_other_time_zones_are_not_final():
    """The bar of Frankfurt for the 5th begins on the 4th at 23:00 UTC."""
    import pandas as pd

    from src.services.horizon_outcomes import completed_bars, normalize_daily_bars
    index = pd.DatetimeIndex(["2027-01-04", "2027-01-05"], tz="Europe/Berlin")
    bars = normalize_daily_bars(pd.DataFrame({"Close": [100.0, 150.0]}, index=index))
    assert list(completed_bars(bars, datetime(2027, 1, 5, 10, tzinfo=UTC))["Close"]) == [100.0]


@pytest.mark.requires_database
def test_fetched_headlines_do_not_replace_known_articles(stored_article, monkeypatch):
    from scripts import backtest as script
    from src.agents import ingestion_agent

    headline = ingestion_agent.NewsArticle(
        source="Reuters Business (via Google News)", title="Something else entirely happened",
        full_text="Something else entirely happened", url=f"http://test/{stored_article.run}",
        published_at=stored_article.published)
    monkeypatch.setattr(script, "FETCH_PAUSE_SECONDS", 0)
    monkeypatch.setattr(script, "_check_quality", lambda: None)
    monkeypatch.setattr(ingestion_agent.IngestionAgent, "_parse_rss_feed", lambda *_: [headline])
    day = stored_article.published.replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(2):  # the first sight may only learn the fingerprint
        result = script.cmd_fetch(
            SimpleNamespace(start=day, end=day + timedelta(days=1), max_articles=10), None, None)
        assert result["saved"] == 0
    with SessionLocal() as db:
        assert db.get(RawNews, stored_article.news_id).title == stored_article.run
        assert db.scalar(select(ProcessedNews.news_id).where(ProcessedNews.news_id == stored_article.news_id))
