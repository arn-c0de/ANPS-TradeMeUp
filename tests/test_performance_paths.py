"""Behaviour of the code paths that were rewritten for speed."""
import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine, delete, select

from src.agents import correlation_analysis_agent as correlation_module
from src.agents.correlation_analysis_agent import CorrelationAnalysisAgent
from src.agents.ingestion_agent import IngestionAgent, NewsArticle
from src.models.database import SessionLocal
from src.models.entities import Entity, EntityRelationship
from src.models.predictions import MarketData
from src.models.raw_news import RawNews
from src.models.system_logs import SystemLog
from src.utils.cache import CACHE_DELETE_BATCH_SIZE, DatabaseCache
from src.utils.db_log_handler import DBLogHandler
from src.utils.file_tail import iter_lines_reversed, tail_lines

# src.services re-exports the instance under the same name, which hides the module
MARKET_DATA_MODULE = import_module("src.services.market_data")


@pytest.mark.parametrize("text", [
    "", "\n", "one", "one\n", "one\ntwo", "a\n\nb\n\n", "\nlead\n", "ü€\r\nx\r\n",
    "".join(f"line {i} ü\n" for i in range(20_000)),
])
def test_reversed_lines_match_a_full_read(tmp_path, text):
    path = tmp_path / "x.log"
    path.write_bytes(text.encode())
    expected = text.replace("\r\n", "\n").split("\n")
    if expected[-1] == "":
        expected.pop()
    assert list(iter_lines_reversed(path)) == expected[::-1]
    assert tail_lines(path, 3) == expected[-3:]


def test_log_tail_hides_oversized_lines_and_retains_neighboring_records(tmp_path):
    path = tmp_path / "oversized.log"
    path.write_text("before\n" + "x" * 250_000 + "\nafter\n", encoding="utf-8")

    assert tail_lines(path, 3) == ["before", "[Log line exceeds the display limit]", "after"]


def test_log_tail_drops_the_partial_line_at_its_read_limit(tmp_path, monkeypatch):
    from src.utils import file_tail

    path = tmp_path / "long.log"
    path.write_text("before\n" + "x" * 250_000 + "secret-fragment\nafter\n", encoding="utf-8")
    monkeypatch.setattr(file_tail, "_MAX_TAIL_BYTES", 13)

    assert tail_lines(path, 10) == ["[Earlier log content exceeds the display limit]", "after"]


def test_every_live_callback_listens_to_its_tab_tick():
    from src.gui.app import app
    from src.gui.utils.ticks import LIVE_TABS

    inputs = {
        (callback["output"], item["id"])
        for callback in app._callback_list for item in callback["inputs"]
    }
    for tab in LIVE_TABS:
        assert any(source == f"tick-{tab}" for _, source in inputs), tab
    on_global_interval = {out for out, source in inputs if source == "interval-component"}
    # Only the ticks themselves and the top bar, which is visible in every tab
    top_bar = {out for out in on_global_interval if "live-status." in out or "continuous-status." in out}
    assert len(top_bar) == 2 and len(on_global_interval) == 3


@pytest.mark.requires_database
def test_log_handler_batches_and_writes_errors_immediately():
    source = f"t{uuid.uuid4().hex[:10]}"
    handler = DBLogHandler(source)
    log = logging.getLogger(source)
    log.propagate = False
    log.setLevel(logging.INFO)
    log.addHandler(handler)

    def messages():
        with SessionLocal() as db:
            return list(db.scalars(
                select(SystemLog.message).where(SystemLog.source == source).order_by(SystemLog.log_id)
            ))
    try:
        log.info("first")
        log.error("boom")
        assert messages() == ["first", "boom"]
        log.info("last")
        handler.close()
        assert messages() == ["first", "boom", "last"]
    finally:
        log.removeHandler(handler)
        with SessionLocal() as db:
            db.execute(delete(SystemLog).where(SystemLog.source == source))
            db.commit()


def _article(tag: str, text: str | None = None) -> NewsArticle:
    return NewsArticle("test-feed", tag, text or tag, f"http://test/{tag}", datetime.now(UTC))


@pytest.mark.requires_database
def test_known_articles_are_skipped_without_an_insert(monkeypatch):
    run = uuid.uuid4().hex
    with SessionLocal() as db:
        agent = IngestionAgent(db)
        try:
            assert agent._save_articles([_article(f"{run}a"), _article(f"{run}b")]) == 2
            attempted = []
            original = agent._save_article
            monkeypatch.setattr(
                agent, "_save_article", lambda a: attempted.append(a.title) or original(a)
            )
            again = [_article(f"{run}a"), _article(f"{run}b", text=f"{run}B "), _article(f"{run}c")]
            assert agent._save_articles(again) == 1
            assert attempted == [f"{run}c"]
        finally:
            db.execute(delete(RawNews).where(RawNews.url.like(f"http://test/{run}%")))
            db.commit()


@pytest.mark.requires_database
def test_ingestion_honors_the_remaining_limit_across_feeds(monkeypatch):
    run = uuid.uuid4().hex
    with SessionLocal() as db:
        agent = IngestionAgent(db, rate_limit_delay=0)
        agent.RSS_FEEDS = [{"name": name, "url": name} for name in ("first", "second", "third")]
        first, second, third = [_article(f"{run}{index}") for index in range(3)]
        replies = {"first": [first], "second": [first, second, third]}
        monkeypatch.setattr(agent, "_parse_rss_feed", lambda url, _: replies[url])
        monkeypatch.setattr("src.agents.ingestion_agent.ARTICLE_LOOKUP_BATCH_SIZE", 1)
        try:
            assert agent.process_batch(limit=0)["feeds_processed"] == 0
            assert agent.process_batch(limit=2) == {
                "success": True, "articles_saved": 2, "feeds_processed": 2,
            }
            stored = db.scalars(select(RawNews.title).where(RawNews.title.like(f"{run}%")))
            assert set(stored) == {first.title, second.title}
        finally:
            db.execute(delete(RawNews).where(RawNews.url.like(f"http://test/{run}%")))
            db.commit()


def test_cache_pattern_deletion_uses_bounded_unlink_batches(monkeypatch):
    deleted = []

    def scan_iter(*, match, count):
        assert match == "stats:*"
        assert count == CACHE_DELETE_BATCH_SIZE
        yield from (f"stats:{index}" for index in range(count + 1))

    def unlink(*keys):
        deleted.append(keys)
        return len(keys)

    cache = DatabaseCache(enabled=False)
    monkeypatch.setattr(cache, "enabled", True)
    monkeypatch.setattr(cache, "redis", SimpleNamespace(scan_iter=scan_iter, unlink=unlink))
    cache.delete("stats:*")
    assert [len(batch) for batch in deleted] == [CACHE_DELETE_BATCH_SIZE, 1]


def test_feeds_keep_their_order_and_host_delay(monkeypatch):
    with SessionLocal() as db:
        agent = IngestionAgent(db, rate_limit_delay=0.5)
    sleeps = []
    monkeypatch.setattr("src.agents.ingestion_agent.sleep", sleeps.append)
    monkeypatch.setattr(agent, "_parse_rss_feed", lambda url, name: [name])
    feeds = [{"name": n, "url": u} for n, u in
             [("1", "http://a/1"), ("2", "http://b/1"), ("3", "http://a/2")]]
    assert agent._fetch_feeds(feeds) == [["1"], ["2"], ["3"]]
    assert sleeps == [0.5]
    assert agent._fetch_feeds([]) == []


def _closes(factor, tz):
    days = pd.bdate_range(end=datetime.now(UTC).date() - timedelta(days=1), periods=40, tz=tz)
    return pd.DataFrame({"Close": [100.0 + factor * ((n * 7) % 11) for n in range(40)]}, index=days)


@pytest.mark.requires_database
def test_correlations_use_downloaded_prices_and_survive_an_outage(monkeypatch):
    run = uuid.uuid4().hex[:6].upper()
    ids = [f"{run}{i}" for i in range(3)]
    # The second one trades on another exchange, the third one has no prices
    prices = {ids[0]: _closes(1, "America/New_York"), ids[1]: _closes(2, "Europe/Berlin")}
    monkeypatch.setattr(correlation_module, "most_mentioned_companies", lambda db, limit: ids)
    monkeypatch.setattr(correlation_module.market_data, "warm_up", lambda *_, **__: None)
    monkeypatch.setattr(correlation_module.market_data, "get_historical_data",
                        lambda ticker, **_: prices.get(ticker))

    def stored():
        with SessionLocal() as db:
            return {(r.entity_from, r.entity_to) for r in db.scalars(
                select(EntityRelationship).where(EntityRelationship.entity_from.in_(ids)))}

    with SessionLocal() as db:
        db.add_all([Entity(entity_id=i, entity_type="company", entity_name=i) for i in ids])
        db.commit()
    try:
        stats = CorrelationAnalysisAgent().process_batch(limit=3)
        assert (stats["entities_processed"], stats["errors"]) == (2, 0)
        assert stored() == {(ids[0], ids[1]), (ids[1], ids[0])}
        prices.clear()
        CorrelationAnalysisAgent().process_batch(limit=3)
        assert len(stored()) == 2
    finally:
        with SessionLocal() as db:
            db.execute(delete(EntityRelationship).where(EntityRelationship.entity_from.in_(ids)))
            db.execute(delete(Entity).where(Entity.entity_id.in_(ids)))
            db.commit()


@pytest.mark.requires_database
def test_bulk_correlations_match_the_pairwise_calculation():
    run = uuid.uuid4().hex[:6].upper()
    ids = [f"{run}{i}" for i in range(4)]
    now = datetime.now(UTC)
    factors = (1, 2, -1)  # the fourth company has no prices at all
    agent = CorrelationAnalysisAgent()
    with SessionLocal() as db:
        db.add_all([Entity(entity_id=i, entity_type="company", entity_name=i) for i in ids])
        db.flush()
        for ticker, factor in zip(ids, factors):
            db.add_all([
                MarketData(ticker=ticker, timestamp=now - timedelta(days=40 - day),
                           close=100 + factor * ((day * 7) % 11))
                for day in range(40)
            ])
        db.flush()
        related = {
            r["entity_id"]: r["correlation"]
            for r in agent.analyze_entity_relationships(db, ids[0], min_correlation=0.4)
        }
        assert set(related) == {ids[1], ids[2]}
        for other, value in related.items():
            assert value == pytest.approx(agent.calculate_price_correlation(db, ids[0], other))
        assert agent.calculate_price_correlation(db, ids[0], ids[3]) is None
        db.rollback()


@pytest.mark.requires_database
def test_news_sentiment_filter_reaches_past_the_newest_articles():
    from src.gui.tabs.news import get_news_feed
    from src.models.database import engine
    from src.models.processed_news import ProcessedNews

    run = uuid.uuid4().hex
    future = datetime.now(UTC) + timedelta(days=3650)
    with SessionLocal() as db:
        try:
            for i in range(120):
                # Only the oldest article is negative
                news = RawNews(
                    news_id=uuid.uuid4(), source=run, title=f"{run}-{i}", full_text="x",
                    url=f"http://test/{run}{i}", content_hash=f"{run}{i}",
                    published_at=future, fetched_at=future - timedelta(minutes=i),
                )
                db.add(news)
                db.flush()
                db.add(ProcessedNews(
                    news_id=news.news_id, sentiment={"overall": -0.9 if i == 119 else 0.8}
                ))
            db.commit()
            assert f"{run}-119" in str(get_news_feed(engine, sources=[run], sentiment="negative"))
            assert f"{run}-0'" in str(get_news_feed(engine, sources=[run], sentiment="positive"))
            assert "No news" in str(get_news_feed(engine, sources=[run], sentiment="neutral"))
        finally:
            ids = select(RawNews.news_id).where(RawNews.source == run)
            db.rollback()
            db.execute(delete(ProcessedNews).where(ProcessedNews.news_id.in_(ids)))
            db.execute(delete(RawNews).where(RawNews.source == run))
            db.commit()


def _provider(monkeypatch, fetch_history=None, fetch_quote=None):
    from src.services.market_data import MarketDataProvider

    provider = MarketDataProvider()
    monkeypatch.setattr(provider, "_fetch_history", fetch_history)
    monkeypatch.setattr(provider, "_fetch_live_price", fetch_quote)
    return provider


def test_concurrent_callers_share_one_download(monkeypatch):
    calls = []

    def download(*args):
        calls.append(args)
        time.sleep(0.05)
        return pd.DataFrame({"Close": [1.0]})

    provider = _provider(monkeypatch, fetch_history=download)
    with ThreadPoolExecutor(8) as pool:
        frames = list(pool.map(lambda _: provider.get_historical_data("AAPL"), range(8)))
    assert len(calls) == 1
    frames[0]["Close"] = 99.0
    assert provider.get_historical_data("AAPL")["Close"].tolist() == [1.0]


def test_symbol_without_data_is_retried_only_after_a_pause(monkeypatch):
    calls = []
    provider = _provider(
        monkeypatch,
        fetch_history=lambda *_: calls.append("history"),
        fetch_quote=lambda *_: calls.append("quote"),
    )
    for _ in range(3):
        assert provider.get_historical_data("GONE") is None
        assert provider.get_live_price("GONE") is None
    assert sorted(calls) == ["history", "quote"]
    monkeypatch.setattr(MARKET_DATA_MODULE, "FAILED_FETCH_TTL", 0)
    provider.get_live_price("GONE")
    assert calls.count("quote") == 2


def test_failed_quote_falls_back_to_the_last_known_price(monkeypatch):
    provider = _provider(monkeypatch, fetch_quote=lambda *_: None)
    old = {"price": 5.0, "timestamp": datetime.now(UTC) - timedelta(minutes=10)}
    provider.cache["AAPL"] = old
    assert provider.get_live_price("AAPL") is old
    assert provider.get_live_price("AAPL") is old


def test_rate_limit_spaces_requests_without_blocking_other_tickers(monkeypatch):
    from src.services.market_data import MarketDataProvider

    provider = MarketDataProvider()
    provider._global_last_request = 0
    waits = []
    clock = SimpleNamespace(time=lambda: 1000.0, sleep=waits.append)
    monkeypatch.setattr(MARKET_DATA_MODULE, "time", clock)
    for symbol in ("A", "B", "A"):
        provider._rate_limit(symbol)
    assert waits == pytest.approx([0.05, 0.1])


@pytest.mark.requires_database
def test_prediction_coverage_and_direction_summary():
    from src.agents.prediction_agent import PredictionAgent
    from src.api.routers.predictions import get_statistics
    from src.models.predictions import Prediction, PredictionOutcome
    from src.services.outcome_queries import predictions_with_outcomes

    run = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    wanted, other = str(uuid.uuid4()), str(uuid.uuid4())
    with SessionLocal() as db:
        before = get_statistics(db)
        db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
        db.flush()

        def add(horizon, news, probabilities):
            row = Prediction(
                prediction_id=uuid.uuid4(), entity_id=run, timestamp=now, horizon=horizon,
                direction_probabilities=probabilities, expected_return={"mean": 0.01},
                confidence=0.5, model_version=run, related_news_ids=news,
            )
            db.add(row)
            return row

        scored = add("1d", [wanted], {"up": 0.5, "down": 0.5})            # a tie is no direction
        add("5d", [other, wanted], {"up": 0.1, "down": 0.6, "flat": 0.3})
        add("20d", [other], {"up": None, "flat": 1.0})
        add("20d", [other], '{"down": 1.0}')                              # SQLite-era string
        db.flush()
        db.add(PredictionOutcome(prediction_id=scored.prediction_id, actual_return=9.0,
                                 horizon_return=2.0,
                                 evaluation_timestamp=now))
        db.flush()

        agent = object.__new__(PredictionAgent)
        impact = SimpleNamespace(entity_id=run, news_id=wanted)
        covered = agent._existing_horizons_by_news(db, [impact])
        assert covered[(run, wanted)] == {"1d", "5d"}
        assert agent._existing_horizons_by_news(db, []) == {}

        after = get_statistics(db)
        assert after["bullish_predictions"] - before["bullish_predictions"] == 0
        assert after["bearish_predictions"] - before["bearish_predictions"] == 2
        assert after["neutral_predictions"] - before["neutral_predictions"] == 2

        rows = predictions_with_outcomes(db, Prediction.model_version == run)
        assert [(row.prediction_id, row.actual_return) for row in rows] == [(scored.prediction_id, 2.0)]
        db.rollback()


def test_large_tables_are_only_built_while_their_tab_is_open():
    """Mounted in hidden tabs, their components kept the browser busy all the time."""
    import dash

    from src.gui.utils.ticks import require_active_tab

    require_active_tab("predictions", "predictions")
    for hidden in ("dashboard", None):
        with pytest.raises(dash.exceptions.PreventUpdate):
            require_active_tab(hidden, "predictions")


def test_opening_a_tab_asks_the_server_only_for_that_tab():
    """Callbacks on ``tabs.active_tab`` ran for every tab and delayed the opened one."""
    from src.gui.app import app

    app._setup_server()
    listeners = [
        callback["output"] for callback in app._callback_list
        if not callback["clientside_function"]
        and {"id": "tabs", "property": "active_tab"} in callback["inputs"]
    ]
    assert listeners == []


def test_page_load_starts_only_what_the_dashboard_shows():
    from src.gui.app import app

    app._setup_server()
    hidden = ("chart-", "layout-", "overlay-", "quick-", "settings-", "btn-run-single", "toggle-fullscreen")
    started = [
        callback["output"] for callback in app._callback_list
        if not callback["clientside_function"] and not callback["prevent_initial_call"]
        and callback["output"].lstrip(".").startswith(hidden)
    ]
    assert started == []


def test_placeholder_charts_keep_the_page_small():
    from src.gui.utils.plot_theme import loading_figure

    figure = loading_figure()
    assert len(json.dumps(figure)) < 1000
    assert figure["layout"]["annotations"][0]["text"] == "Loading..."
    assert figure["layout"]["paper_bgcolor"] == "rgba(0,0,0,0)"
    assert not figure["layout"]["xaxis"]["visible"]


def test_preloading_runs_once_and_hides_private_errors(caplog):
    from flask import Flask, Response

    from src.gui.utils.page_load import cache_versioned_assets, preload_on_page_load

    server, started = Flask(__name__), threading.Event()
    calls = []

    def load():
        calls.append(1)
        started.set()
        raise ValueError("7 shares of ACME")

    server.add_url_rule("/_dash-layout", "layout", lambda: "{}")
    server.add_url_rule("/assets/a.js", "asset", lambda: Response("// Test asset\n", mimetype="application/javascript"))
    preload_on_page_load(server, load)
    cache_versioned_assets(server)
    client = server.test_client()
    client.get("/assets/a.js")
    assert not calls
    for _ in range(3):
        assert client.get("/_dash-layout").status_code == 200
    assert started.wait(5)
    for thread in threading.enumerate():
        if thread.name == "preload":
            thread.join(5)
    assert len(calls) == 1
    assert "ACME" not in caplog.text

    asset = client.get("/assets/a.js?m=1")
    assert asset.status_code == 200 and asset.mimetype == "application/javascript"
    assert "immutable" in asset.headers["Cache-Control"]
    assert "immutable" not in client.get("/assets/a.js").headers.get("Cache-Control", "")
    missing = client.get("/assets/missing/a.js?m=1")
    assert missing.status_code == 404
    assert "immutable" not in missing.headers.get("Cache-Control", "")


def test_outdated_market_data_is_shown_while_it_is_renewed(monkeypatch):
    from src.services.market_data import serve_stale

    downloads, release = [], threading.Event()
    release.set()

    def download(kind, result):
        def fetch(*_):
            release.wait(5)
            downloads.append(kind)
            return result()
        return fetch

    provider = _provider(
        monkeypatch,
        fetch_history=download("history", lambda: pd.DataFrame({"Close": [float(len(downloads))]})),
        fetch_quote=download("quote", lambda: {"price": float(len(downloads)), "timestamp": datetime.now(UTC)}),
    )
    assert provider.get_live_price("ACME")["price"] == 1.0
    assert provider.get_historical_data("ACME")["Close"].tolist() == [2.0]
    provider.cache_timeout = 0
    monkeypatch.setattr(MARKET_DATA_MODULE, "HISTORICAL_CACHE_TTL", 0)

    release.clear()  # Yahoo does not answer
    with serve_stale():
        for _ in range(3):
            assert provider.get_multiple_quotes(["ACME"])["ACME"]["price"] == 1.0
            assert provider.get_historical_data("ACME")["Close"].tolist() == [2.0]
    release.set()
    provider._renewals.shutdown(wait=True)
    assert sorted(downloads) == ["history", "history", "quote", "quote"]  # one renewal each

    # Everyone else waits for current data
    before = len(downloads)
    provider.get_live_price("ACME")
    assert len(downloads) == before + 1


def test_unchanged_table_is_not_sent_again():
    import dash
    from dash import html

    from src.gui.utils.ticks import send_if_changed

    _, digest = send_if_changed(html.Div("a"), None)
    with pytest.raises(dash.exceptions.PreventUpdate):
        send_if_changed(html.Div("a"), digest)
    content, changed = send_if_changed(html.Div("b"), digest)
    assert content.children == "b"
    assert changed != digest


def test_hidden_tabs_do_not_load_with_the_page():
    """Opening a tab loads it, so a startup call only delays the first page view."""
    from src.gui.app import app

    hidden = {f"tick-{tab}" for tab in ("news", "predictions", "simulations", "statistics", "system")}
    loaded_early = [
        callback["output"] for callback in app._callback_list
        if not callback["prevent_initial_call"]
        and hidden & {item["id"] for item in callback["inputs"]}
    ]
    assert loaded_early == []


def test_the_first_tick_loads_the_dashboard_not_the_page_load():
    """A page that opens on another tab asked for all cards of the dashboard."""
    from src.gui.app import app
    from src.gui.utils import ticks

    ticked = {"tick-dashboard", ticks.CALM_TICK}
    loaded_early = [
        callback["output"] for callback in app._callback_list
        if not callback["prevent_initial_call"] and ticked & {item["id"] for item in callback["inputs"]}
    ]
    assert loaded_early == []
    advance = next(callback for callback in app._callback_list if "tick-dashboard.data" in callback["output"])
    assert not advance["prevent_initial_call"]  # or nothing would load the start page
    assert "window.location.hash" in ticks._ADVANCE_ACTIVE_TICK
    assert "performance.timeOrigin" not in ticks._ADVANCE_CALM_TICK  # the first calm tick has to pass


def test_live_callback_keeps_arguments_and_skips_unchanged_content():
    import dash
    from dash import Input, Output, State, html

    from src.gui.utils import ticks

    registered = {}

    class App:
        def callback(self, outputs, inputs, state, **kwargs):
            registered.update(outputs=outputs, state=state, kwargs=kwargs)
            return lambda func: registered.update(func=func)

    @ticks.live_callback(App(), [Output("live-test", "children"), Output("other", "data")],
                         Input("i", "value"), [State("s", "value")], prevent_initial_call=True)
    def update(value, state):
        return html.Div(value), state

    ticks._live_components.discard("live-test")
    *content, digest = registered["func"]("a", 1, None)
    assert content[0].children == "a"
    assert content[1] == 1
    assert len(registered["outputs"]) == 3
    assert registered["kwargs"] == {"prevent_initial_call": True}
    with pytest.raises(dash.exceptions.PreventUpdate):
        registered["func"]("a", 1, digest)
    assert registered["func"]("a", 2, digest)[1] == 2


class _MemoryCache:
    """Stands in for Redis: values pass through JSON, as they do there."""

    enabled = True

    def __init__(self):
        self.values = {}

    def get(self, key):
        return json.loads(self.values[key]) if key in self.values else None

    def set(self, key, value, ttl):
        self.values[key] = json.dumps(value, default=str)


def test_concurrent_callers_of_a_cached_query_share_one_run(monkeypatch):
    cache_module = import_module("src.utils.cache")
    monkeypatch.setattr(cache_module, "db_cache", _MemoryCache())
    runs = []

    @cache_module.cached_query(key_prefix="test:shared")
    def slow(window):
        runs.append(window)
        time.sleep(0.05)
        return {"window": window}

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(slow, ["30d"] * 3 + ["7d"] * 3))
    assert sorted(runs) == ["30d", "7d"]
    assert results == [{"window": "30d"}] * 3 + [{"window": "7d"}] * 3
    assert cache_module._flights == {}


def test_dashboard_views_read_cached_values(monkeypatch):
    accuracy = import_module("src.gui.tabs.dashboard.accuracy")
    performers = import_module("src.gui.tabs.dashboard.performers")
    monkeypatch.setattr(import_module("src.utils.cache"), "db_cache", cache := _MemoryCache())
    now = datetime.now(UTC)
    rows = [{
        "entity_id": "ACME", "entity_name": "Acme", "prediction_id": str(uuid.uuid4()), "decision": "sell",
        "expected_return_pct": -4.0, "risk_score": None, "horizon": "5d",
        "predicted_at": (now - timedelta(days=1)).isoformat(), "actual_return": -1.5,
        "evaluated_at": (now - timedelta(hours=2)).isoformat(),
    }]
    cache.set("dashboard:top_performers:_top_performer_rows:'24h':10", rows, 30)
    cache.set("dashboard:daily_accuracy:_daily_accuracy:30", [["2026-12-31", 3, 4]], 60)

    # Without tables: a query would fail
    engine = create_engine("sqlite://")
    shown = str(performers.get_top_performers(engine, "24h", 10))
    assert "-4.00%" in shown and "-1.50%" in shown and "SELL" in shown
    assert "Error" not in shown
    assert accuracy.get_daily_accuracy(engine, 30) == [(datetime(2026, 12, 31).date(), 3, 4)]


def test_moving_date_ranges_share_a_cache_key_within_a_minute():
    window = import_module("src.gui.tabs.statistics.sentiment")._cache_window
    start = datetime(2026, 12, 1, 8, 30, 12, 5, tzinfo=UTC)
    end = datetime(2026, 12, 2, 8, 30, 12, 5, tzinfo=UTC)
    later = timedelta(seconds=30)
    assert window(start, end) == window(start + later, end + later)
    # Never narrower than asked for
    assert window(start, end) == ("2026-12-01T08:30:00+00:00", "2026-12-02T08:31:00+00:00")
    assert window(None, None) == (None, None)


def test_failed_queries_are_not_kept(monkeypatch):
    cache_module = import_module("src.utils.cache")
    monkeypatch.setattr(cache_module, "db_cache", cache := _MemoryCache())
    replies = [[], [{"value": "ACME"}], [{"value": "other"}]]

    @cache_module.cached_query(key_prefix="test:options", skip_empty=True)
    def options():
        return replies.pop(0)

    assert [options(), options(), options()] == [[], [{"value": "ACME"}], [{"value": "ACME"}]]
    assert len(cache.values) == 1


@pytest.mark.requires_database
def test_news_feed_reads_no_article_on_its_own():
    from sqlalchemy import event

    from src.gui.tabs.news import get_news_feed
    from src.models.processed_news import ProcessedNews

    run, now = uuid.uuid4().hex, datetime.now(UTC)
    with SessionLocal() as db, db.get_bind().connect() as connection:
        outer = connection.begin()
        statements = []
        event.listen(connection, "before_cursor_execute", lambda *args: statements.append(args[2]))
        try:
            with SessionLocal(bind=connection) as own:
                for i in range(5):
                    news_id = uuid.uuid4()
                    own.add(RawNews(news_id=news_id, source=run, title=f"{run}-{i}", full_text="x",
                                    url=f"http://test/{run}{i}", content_hash=f"{run}{i}",
                                    published_at=now, fetched_at=now))
                    own.flush()
                    own.add(ProcessedNews(news_id=news_id, sentiment={"overall": 0.8}))
                own.flush()
                statements.clear()
                # A session on the same connection sees the rows, which are never committed
                assert "Positive" in str(get_news_feed(connection, sources=[run]))
        finally:
            outer.rollback()
    assert len(statements) <= 3  # the articles, their impact and their companies


@pytest.mark.requires_database
def test_names_for_linking_news_are_those_of_the_signals():
    from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
    from src.models.predictions import Prediction
    from src.services.portfolio_advice import SIGNAL_MAX_AGE_DAYS, load_news_names, load_signals

    run, now = uuid.uuid4().hex[:8].upper(), datetime.now(UTC)
    usual = {"horizon": "5d", "created_at": now, "model_version": "test"}
    cases = {
        "GOOD": usual,
        "SHORT": {**usual, "horizon": "1d"},
        "OLD": {**usual, "created_at": now - timedelta(days=SIGNAL_MAX_AGE_DAYS + 1)},
        "TWICE": {**usual, "model_version": ENSEMBLE_MODEL_VERSION},
        "SECTOR": usual,
    }
    with SessionLocal() as db:
        try:
            for name, values in cases.items():
                db.add(Entity(entity_id=f"{run}{name}", entity_name=f"Name {name}",
                              entity_type="sector" if name == "SECTOR" else "company"))
                db.flush()
                db.add(Prediction(entity_id=f"{run}{name}", timestamp=now, confidence=0.5, expected_return={"mean": 1},
                                  direction_probabilities={"up": 0.6, "flat": 0.2, "down": 0.2}, **values))
            db.flush()
            names, signals = load_news_names(db), load_signals(db)
        finally:
            db.rollback()
    assert {key: (n.entity_id, n.name) for key, n in names.items()} == {
        key: (s.entity_id, s.name) for key, s in signals.items()}
    assert [key for key in names if key.startswith(run)] == [f"{run}GOOD"]


@pytest.mark.requires_database
def test_index_trends_count_the_predictions(monkeypatch):
    from src.gui.tabs.statistics import stocks
    from src.models.database import engine

    monkeypatch.setattr(stocks, "_load_index_constituents", dict)
    assert "No tracked stocks" in str(stocks.get_index_trends(engine))


def test_restoring_the_saved_charts_asks_the_server_for_nothing():
    """The browser restores them on every page load, also while the tab is closed."""
    from src.gui.app import app

    listening = [callback for callback in app._callback_list
                 if any(item["id"] == "chart-tabs-store" for item in callback["inputs"])]
    assert listening and all(callback["clientside_function"] for callback in listening)
    assert any(callback["output"] == "open-charts.data" for callback in listening)
