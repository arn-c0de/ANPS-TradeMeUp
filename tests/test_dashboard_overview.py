"""Dashboard cards that sum up the other tabs."""
import json
import uuid
from datetime import date, timedelta

import pytest

from src.gui.tabs import dashboard_overview as overview
from src.gui.tabs.dashboard_portfolio import portfolio_card
from src.models.data_quality import DataQualityScore
from src.models.database import SessionLocal, utc_now
from src.models.entities import Entity, NewsEntityMapping, NewsTopic
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.portfolio_ledger import Ledger
from src.services.portfolio_valuation import CurrencyConverter, Holding, Portfolio


def _text(component) -> str:
    """Everything a reader sees, without icons and attributes."""
    if component is None:
        return ""
    if isinstance(component, (list, tuple)):
        return "".join(map(_text, component))
    return _text(component.children) if hasattr(component, "children") else \
        str(component) if isinstance(component, (str, int, float)) else ""


def _holding(symbol, broker="A", **values):
    return Holding(symbol, symbol, (broker,), "Technology", "EQUITY", symbol, 1.0, date(2026, 1, 1), **values)


def _portfolio(*holdings):
    return Portfolio("EUR", list(holdings), Ledger(), [], {}, CurrencyConverter("EUR"))


def test_portfolio_card_sums_brokers_and_ranks_moves():
    shown = _text(portfolio_card(_portfolio(
        _holding("AAA", "A", cost=80.0, value=110.0, day_change=10.0),
        _holding("AAA", "B", cost=80.0, value=110.0, day_change=10.0),
        _holding("BBB", cost=100.0, value=80.0, day_change=-20.0),
        _holding("CCC", cost=50.0),
    )))
    assert "€300.00" in shown and "3 securities, 1 without price" in shown
    assert "€0.00 (0.00%)" in shown  # +20 and -20
    assert "+€40.00 (+15.38%)" in shown  # the security without a price counts in neither
    assert shown.index("BBB") < shown.index("AAA")  # -20% moved more than +10%


def test_portfolio_card_without_holdings_or_prices():
    assert "No holdings yet" in _text(portfolio_card(_portfolio()))
    assert "No prices" in _text(portfolio_card(_portfolio(_holding("AAA", cost=1.0))))


def test_signals_card_judges_its_own_hit_rate():
    data = {"up": 0, "down": 1, "flat": 1, "ended": 12, "hit_rate": 0.9, "top": [
        {"id": "AAA", "name": "Acme", "direction": "down", "expected": -2.5, "count": 1, "prediction": "p1"},
        {"id": "BBB", "name": "Bolt", "direction": "flat", "expected": 0.5, "count": 2, "prediction": None}]}
    assert "No predictions" in _text(overview.signals_card({**data, "top": []}))
    card = overview.signals_card(data)
    shown = _text(card)
    assert "Acme" in shown and "-2.50%" in shown and "1 falling" in shown and "1 unclear" in shown
    assert "too few to judge (12)" in shown and "90%" not in shown
    assert "'index': 'p1'" in str(card)
    assert "48% of 500" in _text(overview.signals_card({**data, "ended": 500, "hit_rate": 0.48}))
    # Bars of predictions without a proven hit rate are hatched, and the card says so
    for ended, hit_rate, unproven in ((12, 0.9, True), (500, 0.48, True), (500, 0.6, False)):
        card = overview.signals_card({**data, "ended": ended, "hit_rate": hit_rate})
        assert ("unproven" in card.className) == ("Hatched" in _text(card)) == unproven


def test_bars_of_rises_and_falls_share_one_scale():
    def bar(*args):
        return overview.direction_bar(*args).children.style

    assert bar(0.3, 0.6, "", "") == {"left": "50.0%", "width": "25.0%"}
    assert bar(-9, 0.6, "", "") == {"right": "50.0%", "width": "50.0%"}
    # Zero at a quarter: the largest fall fills the left part, the largest rise the right one
    assert bar(-1, 1, "", "", 25) == {"right": "75.0%", "width": "25.0%"}
    assert bar(3, 3, "", "", 25) == {"left": "25.0%", "width": "75.0%"}
    assert bar(None, 0, "", "", 0)["width"] == "0.0%"


def test_health_card_tells_errors_and_a_stopped_pipeline():
    now, old = utc_now().isoformat(), (utc_now() - timedelta(days=3)).isoformat()
    good = {"latest": {"Article fetched": now}, "errors": 0, "warnings": 2}
    assert "Everything is up to date" in _text(overview.health_card(good))
    stopped = _text(overview.health_card({**good, "latest": {"Article fetched": old, "Prediction made": None}}))
    assert "no new results" in stopped and "3d ago" in stopped and "never" in stopped
    assert "Agent Control" in stopped
    failed = _text(overview.health_card({**good, "errors": 1, "last_error": {
        "time": now, "component": "Agent", "message": "It broke"}}))
    assert "Errors in the last 24 hours" in failed and "Agent" in failed and "It broke" in failed


def test_a_failing_card_does_not_raise_or_show_the_cause():
    def load():
        raise RuntimeError("secret connection")

    shown = _text(overview._safely(overview.mood_card, load))
    assert "Could not be loaded" in shown and "secret" not in shown


@pytest.mark.requires_database
def test_mood_counts_articles_without_reprints(monkeypatch):
    run = uuid.uuid4().hex[:6].upper()
    with SessionLocal() as db:
        # Nothing is committed: the queries run in this transaction
        class Same:
            def __init__(self, _engine):
                pass

            def __enter__(self):
                return db

            def __exit__(self, *_):
                return False

        monkeypatch.setattr(overview, "Session", Same)
        before = overview._news_mood(None)
        db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
        db.flush()
        first = None
        for sentiment, reprint in ((0.8, False), (0.9, True), (-0.7, False), (0.0, False)):
            news_id = uuid.uuid4()
            db.add(RawNews(news_id=news_id, source="test", title=run, full_text="text", content_hash=news_id.hex,
                           url=f"https://test/{news_id}", published_at=utc_now()))
            db.flush()
            db.add_all([
                ProcessedNews(news_id=news_id, sentiment={"overall": sentiment}),
                DataQualityScore(news_id=news_id, quality_score=1, validation_flags={},
                                 duplicate_of=first if reprint else None),
                NewsEntityMapping(news_id=news_id, entity_id=run, confidence=1, sentiment=sentiment),
                NewsTopic(news_id=news_id, topic="oil"),
            ])
            db.flush()
            first = first or news_id
        mood = json.loads(json.dumps(overview._news_mood(None)))
        db.rollback()
    if before.get("window", "last 24 hours") == "last 24 hours" and before["total"] == 0:
        assert (mood["total"], mood["positive"], mood["negative"]) == (3, 1, 1)
        assert mood["topics"] == [["oil", 3]]
        [[entity, _, count, average]] = mood["companies"]
        assert (entity, count) == (run, 3) and average == pytest.approx(0.1 / 3)
    assert mood["window"] == "last 24 hours"


@pytest.mark.requires_database
def test_queries_of_the_cards_run():
    from src.models.database import engine

    for render, load in ((overview.signals_card, lambda: overview._strongest_signals(engine, 5)),
                         (overview.mood_card, lambda: overview._news_mood(engine)),
                         (overview.health_card, lambda: overview._pipeline_health(engine))):
        assert _text(render(load()))


@pytest.mark.requires_database
def test_the_latest_error_has_no_secrets_or_traceback():
    from src.models.database import engine
    from src.models.system_logs import SystemLog

    with SessionLocal() as db:
        # In the future, so that it is the latest whatever else is stored
        entry = SystemLog(level="ERROR", source="test", component="Agent", timestamp=utc_now() + timedelta(minutes=5),
                          message="Call failed: api_key=abcdef123456\nTraceback (most recent call last)")
        db.add(entry)
        db.commit()
        try:
            error = overview._pipeline_health(engine)["last_error"]
        finally:
            db.delete(entry)
            db.commit()
    assert error["message"].startswith("Call failed") and error["component"] == "Agent"
    assert "abcdef123456" not in error["message"] and "Traceback" not in error["message"]


def test_top_performers_fall_back_to_a_longer_period(monkeypatch):
    from src.gui.tabs.dashboard import performers

    row = {"entity_id": "AAA", "entity_name": "Acme", "prediction_id": "p", "decision": "buy",
           "expected_return_pct": 2.0, "risk_score": 0.2, "horizon": "5d", "predicted_at": None,
           "actual_return": 1.0, "evaluated_at": None}
    monkeypatch.setattr(performers, "_top_performer_rows", lambda _engine, period, _limit: [row] * (period == "30d"))
    assert "Nothing in the last 24h, showing 30d" in _text(performers.get_top_performers(None, "24h"))
    assert "Nothing" not in _text(performers.get_top_performers(None, "30d"))
    monkeypatch.setattr(performers, "_top_performer_rows", lambda *_: [])
    assert "Acme" not in _text(performers.get_top_performers(None, "24h"))


@pytest.mark.requires_database
def test_recent_news_names_the_companies():
    from sqlalchemy import delete

    from src.gui.tabs.dashboard.data import get_recent_news
    from src.models.database import engine

    run, news_id = uuid.uuid4().hex[:6].upper(), uuid.uuid4()
    ids = [f"{run}{n}" for n in range(4)]
    with SessionLocal() as db:
        try:
            db.add_all(Entity(entity_id=i, entity_type="company", entity_name=f"Firm {i}") for i in ids)
            db.add(RawNews(news_id=news_id, source="test", title=run, full_text="text", content_hash=news_id.hex,
                           url=f"https://test/{news_id}", published_at=utc_now(),
                           fetched_at=utc_now() + timedelta(minutes=5)))
            db.flush()
            db.add_all(NewsEntityMapping(news_id=news_id, entity_id=i, confidence=1) for i in ids)
            db.commit()
            shown = str(get_recent_news(engine, 1))
        finally:
            db.rollback()
            db.execute(delete(NewsEntityMapping).where(NewsEntityMapping.news_id == news_id))
            db.execute(delete(RawNews).where(RawNews.news_id == news_id))
            db.execute(delete(Entity).where(Entity.entity_id.in_(ids)))
            db.commit()
    assert all(f"Firm {i}" in shown for i in ids) and "'+1'" in shown


def test_horizons_end_after_sessions_without_weekends_and_holidays():
    from src.services.event_calendar import last_session

    friday = date(2026, 3, 6)
    assert last_session(friday, "1d") == date(2026, 3, 9)
    assert last_session(date(2026, 3, 7), "1d") == date(2026, 3, 10)  # enters on Monday
    assert last_session(friday, "5d") == date(2026, 3, 13)
    assert last_session(date(2026, 12, 24), "1d") == date(2026, 12, 28)  # Christmas is a Friday


def test_calendar_days_follow_the_clock_of_the_user(monkeypatch):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from src.gui.tabs import dashboard_calendar

    monkeypatch.setattr(dashboard_calendar, "local_time", lambda time: time.astimezone(ZoneInfo("Europe/Berlin")))
    event = {"date": "2027-01-01", "text": "Closed", "cities": "New York"}
    # Still 1 January in New York
    shown = _text(dashboard_calendar.calendar_card([["2027-01-01", 3]], [event], datetime(2027, 1, 2, 2, tzinfo=UTC)))
    assert "Today" not in shown and "Fri, 01 Jan3" in shown and "no result yet" not in shown


def test_calendar_card_separates_open_and_waiting_predictions():
    from datetime import UTC, datetime

    from src.gui.tabs.dashboard_calendar import calendar_card

    now = datetime(2026, 3, 10, 15, tzinfo=UTC)
    ending = [["2026-03-09", 7], *([f"2026-03-{day}", 2] for day in range(10, 18))]
    shown = _text(calendar_card(ending, [{"date": "2026-04-03", "text": "Closed: Good Friday", "cities": "London"}], now))
    assert "Today2Tomorrow2Thu, 12 Mar2" in shown and "Later6" in shown
    assert "Ended, no result yet7" in shown and "Fri, 03 AprClosed: Good FridayLondon" in shown
    assert "No open predictions" in _text(calendar_card([], [], now))


@pytest.mark.requires_database
def test_ending_predictions_follow_the_close_in_new_york():
    from sqlalchemy import delete

    from src.gui.tabs import dashboard_calendar
    from src.models.database import engine
    from src.models.predictions import Prediction
    from src.services.event_calendar import last_session

    def total():
        return dict(map(tuple, dashboard_calendar._ending_predictions(engine)))

    run = uuid.uuid4().hex[:6].upper()
    made = utc_now() - timedelta(days=3)
    before = total()
    with SessionLocal() as db:
        try:
            db.add(Entity(entity_id=run, entity_type="company", entity_name=run, metadata_={"current_price": 1}))
            db.flush()
            db.add(Prediction(entity_id=run, timestamp=made, created_at=made, horizon="5d", model_version=run,
                              direction_probabilities={"up": 1}, expected_return={"mean": 0}, confidence=0.5))
            db.commit()
            after = total()
        finally:
            db.rollback()
            db.execute(delete(Prediction).where(Prediction.entity_id == run))
            db.execute(delete(Entity).where(Entity.entity_id == run))
            db.commit()
    added = [day for day in after if after[day] != before.get(day, 0)]
    local = made.astimezone(dashboard_calendar.ZoneInfo("America/New_York"))
    entry = local.date() + timedelta(days=local.hour >= 16)
    assert added == [last_session(entry, "5d").isoformat()]


def test_a_failed_query_is_not_shown_as_an_empty_database():
    from sqlalchemy import create_engine

    from src.gui.tabs.dashboard import accuracy, data

    engine = create_engine("sqlite://")  # without tables
    for shown in (data.get_metrics(engine), data.get_recent_news(engine),
                  accuracy.create_horizon_accuracy(accuracy.get_horizon_accuracy(engine))):
        text = _text(shown)
        assert "Could not be loaded" in text and "empty" not in text and "No finished" not in text
    assert "No finished predictions" in _text(accuracy.create_horizon_accuracy({}))


def test_every_card_can_be_hidden():
    from src.gui.tabs.dashboard.layout import create_layout

    shown = str(create_layout())
    assert len(overview._HIDEABLE) == 13
    for card, title in overview._HIDEABLE:
        assert shown.count(f"id='{card}'") == 1 and f"'value': '{card}'" in shown, title


@pytest.mark.requires_database
def test_the_number_of_articles_about_holdings_can_be_limited():
    from sqlalchemy import delete

    from src.gui.tabs.portfolio.news import holdings_news

    run, news_ids = uuid.uuid4().hex[:6].upper(), [uuid.uuid4() for _ in range(4)]
    with SessionLocal() as db:
        try:
            db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
            db.add_all(RawNews(news_id=i, source="test", title=f"{run}-{n}", full_text="text", content_hash=i.hex,
                               url=f"https://test/{i}", published_at=utc_now() - timedelta(hours=n))
                       for n, i in enumerate(news_ids))
            db.flush()
            db.add_all(NewsEntityMapping(news_id=i, entity_id=run, confidence=1) for i in news_ids)
            db.commit()
            shown = _text(holdings_news([_holding(run, cost=1.0)], 3))
        finally:
            db.rollback()
            db.execute(delete(NewsEntityMapping).where(NewsEntityMapping.news_id.in_(news_ids)))
            db.execute(delete(RawNews).where(RawNews.news_id.in_(news_ids)))
            db.execute(delete(Entity).where(Entity.entity_id == run))
            db.commit()
    assert [f"{run}-{n}" in shown for n in range(4)] == [True, True, True, False]


def test_a_hidden_card_is_neither_loaded_nor_sent():
    import dash

    from src.gui.utils import ticks

    registered, calls = [], []

    class App:
        def callback(self, outputs, inputs, state, **_):
            registered.append(inputs)
            return lambda func: registered.append(func) or func

    try:
        for prop in ("children", "figure"):
            @ticks.live_callback(App(), dash.Output("hide-test", prop), ticks.calm_tick(), card="my-card")
            def content(tick):
                calls.append(tick)
                return f"content {tick}"
    finally:
        ticks._live_components.discard("hide-test")
    inputs, text, _, chart = registered
    assert inputs[0].component_id == ticks.HIDDEN_CARDS
    shown, digest = text(["other"], 1, None)
    emptied, empty_digest = text(["my-card"], 2, digest)
    assert (shown, emptied, calls) == ("content 1", None, [1])
    with pytest.raises(dash.exceptions.PreventUpdate):
        text(["my-card"], 3, empty_digest)
    assert text([], 4, empty_digest)[0] == "content 4"
    with pytest.raises(dash.exceptions.PreventUpdate):
        chart(["my-card"], 5, None)


def test_all_cards_that_can_be_hidden_stop_loading():
    from src.gui.app import app

    listening = {output.rpartition(".")[0] for output, callback in app.callback_map.items()
                 for i in callback["inputs"] if i["id"] == "overview-hidden"}
    for body_id in ("overview-portfolio", "overview-portfolio-news", "overview-signals", "overview-mood",
                    "overview-simulations", "overview-connections", "overview-health", "recent-news-table",
                    "market-regime-display", "top-performers-list", "horizon-accuracy", "performance-chart",
                    "overview-calendar", "server-logs-display", "live-agent-activity"):
        assert any(body_id + "." in output for output in listening), body_id


def test_health_card_names_the_steps_with_open_articles():
    from src.services.backlog import COUNT_PENDING

    assert set(COUNT_PENDING) <= set(overview.BACKFILL_PHASES)
    data = {"latest": {"Article fetched": utc_now().isoformat()}, "errors": 0, "warnings": 0}
    shown = _text(overview.health_card({**data, "waiting": {"quality": 0, "content": 1200}}))
    assert "Content Understanding 1,200" in shown and "Quality" not in shown
    assert "Articles waitingnone" in _text(overview.health_card({**data, "waiting": {"quality": 0}}))
