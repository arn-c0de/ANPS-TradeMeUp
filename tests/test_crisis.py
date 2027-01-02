"""Crisis level from news and markets, and the emergency mode of the portfolio."""
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from src.services import market_crisis as crisis
from src.services.market_crisis import ALERT, CALM, EMERGENCY, TENSE, Markets, News, Situation
from src.services.portfolio_advice import Limits, OrderRules, Signal
from src.services.portfolio_crisis import is_active, plan_sales
from src.services.portfolio_valuation import Holding

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)
SHOCK, NERVOUS, QUIET = Markets(35, -6), Markets(26, -1), Markets(15, 1)


def news(alarming=0, articles=100, sources=5, usual=0.08, rising=False):
    return News(articles, alarming, sources, alarming / articles if articles else 0.0, usual, rising)


def holding(symbol, value, asset_type="EQUITY", quantity=10.0):
    return Holding(symbol, symbol, ("A",), "Technology", asset_type, symbol, quantity, date(2026, 1, 1),
                   value, value / quantity, "EUR", value, 0.0)


def signal(symbol, score):
    return Signal(symbol, symbol, score, score * 10, 8.0, 3, None)


@pytest.mark.parametrize("title, expected", [
    ("US and Israel Reignite Iran Conflict With Wave of Attacks military airstrikes on Iran", True),
    ("US, Israel launch fresh strikes on Iran, Axios reporter says", True),
    ("UK withdraws diplomats from Iran as fears rise", True),
    ("Russia and Ukraine accuse each other before New Year truce expires: ceasefire violations", True),
    ("Ceasefire collapses after missile attack", True),
    ("Oil falls as Iran and Israel agree to a ceasefire in the war", False),
    ("Winter storm batters California, cuts power", False),
    ("Italian utility A2A says customer data stolen in cyberattack", False),
    ("Houthis deploy mines at oil chokepoint in southern Red Sea", True),
    ("Anglo American sells two copper mines", False),
    ("Supermarkets start a price war", False),
    ("Auto workers extend strike", False),
    ("Streaming wars heat up as subscriber numbers fall", False),
    ("Union announces new strikes at German airports", False),
    ("Airline profit still below pre-pandemic level", False),
    ("Escalating costs weigh on builders", False),
    ("US strikes trade deal with Japan", False),
    ("Israel and Hamas agree to end war", False),
    ("World War III fears grow", True),
    ("Israel strikes Iranian nuclear sites", True),
    ("Iran closes Strait of Hormuz", True),
    ("Aid workers killed in air strikes", True),
    ("Stocks crash as trading is halted", True),
    ("Despite ceasefire talks, Russia launches missile attack on Kyiv", True),
])
def test_only_dangers_for_all_markets_are_alarming(title, expected):
    assert crisis.is_alarming(title, None) is expected


@pytest.mark.parametrize("figures, level", [
    (news(2), 0),
    (news(13), 1),                       # 13% instead of 8%
    (news(13, rising=True), 2),          # and it has just started
    (news(13, rising=True, sources=1), 0),  # a single source
    (news(25), 2),
    (news(25, usual=0.30), 2),           # a long crisis does not become normal
    (news(6, usual=None), 1),
    (news(5, articles=10), None),
])
def test_news_are_compared_with_usual_days(figures, level):
    assert figures.level == level


@pytest.mark.parametrize("alarming, markets, level", [
    (0, QUIET, CALM), (0, None, CALM), (0, NERVOUS, TENSE), (13, QUIET, TENSE), (13, NERVOUS, ALERT),
    (25, QUIET, ALERT), (25, NERVOUS, ALERT), (25, None, ALERT), (0, SHOCK, ALERT), (13, SHOCK, EMERGENCY),
])
def test_an_emergency_takes_news_and_markets(alarming, markets, level):
    assert Situation(news(alarming), markets).level == level


def test_without_news_the_markets_decide():
    assert Situation(news(articles=0), SHOCK).level == EMERGENCY


def test_news_get_worse_compared_with_the_day_before():
    def rows(count, hours):
        return [SimpleNamespace(title="Missile attack", event_subtype=None, summary_short=None, url="https://x",
                                source=f"s{i}", sentiment=-0.6, published_at=NOW - timedelta(hours=hours)) for i in range(count)]
    totals = {"recent": 50, "yesterday": 50, "before": 200}
    found = crisis.count_news(rows(8, 2) + rows(3, 30) + rows(7, 100), totals, NOW)
    assert (found["alarming"], found["usual_share"], found["rising"]) == (8, 0.05, True)
    assert found["previous_share"] == 0.06 and len(found["evidence"]) == 8
    assert found["evidence"][0]["words"] == ["missile"]
    assert not crisis.count_news(rows(8, 2) + rows(8, 30), totals, NOW)["rising"]
    assert crisis.count_news([], {**totals, "before": 20}, NOW)["usual_share"] is None


def test_markets_need_current_prices():
    days = pd.date_range("2026-12-21", periods=8)
    stocks, vix = pd.Series([100.0] * 7 + [94.0], days), pd.Series([32.0] * 8, days)
    found = crisis.measure_markets(stocks, vix, date(2026, 12, 29))
    assert found.change == pytest.approx(-6) and found.level == 2
    assert found.closes == ((date(2026, 12, 23), 100.0), (date(2026, 12, 28), 94.0))
    assert crisis.measure_markets(stocks, vix, date(2027, 1, 20)) is None
    assert crisis.measure_markets(None, vix, date(2026, 12, 29)) is None


@pytest.mark.parametrize("mode, level, active", [
    ("auto", SHOCK, True), ("auto", QUIET, False), (None, QUIET, False), ("on", QUIET, True), ("off", SHOCK, False)])
def test_automatic_follows_the_situation(mode, level, active):
    assert is_active(mode, Situation(news(13), level)) is active


def sales(holdings, signals=(), **options):
    limits, rules = options.pop("limits", Limits(position=0.5)), options.pop("rules", OrderRules())
    result = plan_sales(holdings, {s.entity_id: s for s in signals}, limits, rules, **options)
    return {s.holding.symbol: (round(s.amount, 2), s.reasons) for s in result.sales}, result


def test_a_crisis_alone_is_no_reason_to_sell():
    found, result = sales([holding("A", 500), holding("B", 500), holding("F", 5000, "ETF")])
    assert found == {} and result.severe_loss == pytest.approx(2040)


def test_lumps_and_bad_news_are_sold():
    holdings = [holding("BIG", 700), holding("BAD", 200), holding("OK", 100)]
    found, _ = sales(holdings, [signal("BAD", -0.3)])
    assert found == {"BIG": (200, ("above your 50% limit",)), "BAD": (100, ("bad news about it",))}
    assert "BAD" not in sales(holdings, [signal("BAD", -0.3)], trust_signals=False)[0]


def test_money_needed_soon_is_raised_from_stocks_before_funds():
    holdings = [holding("F", 5000, "ETF"), holding("A", 400), holding("B", 300)]
    found, result = sales(holdings, cash=100, needed=600)
    assert {k: v[0] for k, v in found.items()} == {"A": 400, "B": 100} and result.missing == 0
    found, result = sales(holdings, cash=100, needed=10_000)
    assert {k: v[0] for k, v in found.items()} == {"F": 5000, "A": 400, "B": 300} and result.missing == 4200


def test_whole_shares_are_rounded_up_to_raise_enough():
    found, result = sales([holding("A", 1000), holding("B", 1000)], needed=250, rules=OrderRules(whole_shares=True))
    assert found["A"][0] == 300 and result.missing == 0


def test_views_explain_the_plan(monkeypatch):
    from src.gui.tabs import dashboard_crisis
    from src.gui.tabs.portfolio import crisis as tab
    assert dashboard_crisis.banner(Situation(news(0), QUIET)) is None
    line, details = dashboard_crisis.banner(Situation(news(25), None)).children.children  # closed at first
    assert "Crisis warning" in str(line) and "#portfolio" in str(line) and "No current prices" in str(line)
    assert "Why this level" in str(details)
    plan = SimpleNamespace(holdings=[holding("BIG", 900), holding("X", 100)], signals={}, limits=Limits(0.5),
                           rules=OrderRules(), cash=0.0, failing=True, unproven=True, hit_count=200, hit_rate=0.45,
                           yardstick="a coin toss")
    calls = []
    monkeypatch.setattr(tab, "make_plan", lambda *args: calls.append(args) or plan)
    monkeypatch.setattr(tab, "load_situation", lambda: Situation(news(13), QUIET))
    assert "not active" in str(tab.emergency_view("EUR", "auto", None, Limits(), OrderRules())) and not calls
    shown = str(tab.emergency_view("EUR", "on", None, Limits(), OrderRules()))
    assert "above your 50% limit" in shown and "portfolio-order" in shown and "coin toss" in shown
    assert "90.0% of your holdings and cash" in shown and "45% of 200" in shown
    assert calls[0][4] is True  # purchases are paused


def test_the_warning_can_be_traced_to_figures_and_articles():
    from src.gui.tabs.dashboard_crisis import situation_view
    article = {"title": "Missile attack", "url": "https://x/1", "source": "wire", "sentiment": -0.6,
               "published_at": NOW.isoformat(), "words": ["missile"]}
    figures = News(100, 25, 5, 0.25, 0.08, False, 0.2, (article,))
    shown = str(situation_view(Situation(figures, NERVOUS)))
    assert "News: alarming. Markets: nervous. Together that is the level Alert." in shown
    assert "it would also take a market shock" in shown
    assert "from 16.0% (reached)" in shown and "from 25 (reached)" in shown and "from 30 (reached)" not in shown
    assert "the latest 1 of 25" in shown and "Counted because of: missile" in shown and "https://x/1" in shown
    for other in (Situation(news(0), SHOCK), Situation(news(articles=0), SHOCK), Situation(news(usual=None), None)):
        assert "Together that is the level" in str(situation_view(other))


def test_negative_articles_that_do_not_count_say_why():
    from src.gui.tabs.dashboard_crisis import situation_view
    rows = [SimpleNamespace(title=title, event_subtype=None, summary_short=None, url="https://x/1", source="wire",
                            sentiment=-0.6, published_at=NOW - timedelta(hours=hours)) for title, hours in (
        ("Missile attack", 1), ("Winter storm cuts power", 1), ("Fears fade as war ends", 1), ("Old storm", 30))]
    found = crisis.count_news(rows, {"recent": 50, "yesterday": 50, "before": 200}, NOW)
    assert (found["alarming"], found["left_out_count"]) == (1, 2)
    shown = str(situation_view(Situation(News(**found), None)))
    assert "names no danger" in shown and "the danger is ending (war)" in shown and "Old storm" not in shown


def test_threat_words_are_whole_and_listed_once():
    assert crisis.judge("Troops invade after escalation", "troops", None)[0] == ["troops", "invade", "escalation"]


def test_bad_news_carry_their_signal():
    _, result = sales([holding("BAD", 200), holding("OK", 300)], [signal("BAD", -0.3)], limits=Limits(position=1))
    assert [(s.holding.symbol, s.signal.score) for s in result.sales] == [("BAD", -0.3)]
    assert "-0.10 or below" in result.sales[0].details[0]


@pytest.mark.requires_database
def test_news_are_read_without_reprints():
    from sqlalchemy import delete

    from src.models.data_quality import DataQualityScore
    from src.models.database import SessionLocal, utc_now
    from src.models.processed_news import ProcessedNews
    from src.models.raw_news import RawNews
    load = crisis._load_news.__wrapped__
    before, ids = load(), [uuid.uuid4() for _ in range(4)]
    with SessionLocal() as db:
        try:
            for news_id, sentiment, reprint in zip(ids, (-0.6, -0.6, 0.0, -0.6), (False, True, False, False),
                                                   strict=True):
                kind = "product" if news_id == ids[3] else "crisis"
                db.add(RawNews(news_id=news_id, source="test", title="Missile attack", full_text="text",
                               content_hash=news_id.hex, url=f"https://test/{news_id}", published_at=utc_now()))
                db.flush()
                db.add_all([
                    ProcessedNews(news_id=news_id, sentiment={"overall": sentiment}, event_type=kind),
                    DataQualityScore(news_id=news_id, quality_score=1, validation_flags={},
                                     duplicate_of=ids[0] if reprint else None)])
                db.flush()
            db.commit()
            after = load()
        finally:
            db.rollback()
            for model in (DataQualityScore, ProcessedNews, RawNews):
                db.execute(delete(model).where(model.news_id.in_(ids)))
            db.commit()
    assert (after["articles"] - before["articles"], after["alarming"] - before["alarming"]) == (3, 1)


@pytest.mark.requires_database
def test_evidence_lists_the_articles_behind_a_signal():
    from dataclasses import replace

    from src.models.database import SessionLocal, utc_now
    from src.models.entities import Entity, NewsEntityMapping
    from src.models.processed_news import ProcessedNews
    from src.models.raw_news import RawNews
    from src.services.portfolio_advice import load_evidence
    ids = [uuid.uuid4() for _ in range(2)]
    with SessionLocal() as db:
        try:
            db.add(Entity(entity_id="EVTEST", entity_name="Evidence test", entity_type="company"))
            for age, news_id in enumerate(ids):
                db.add(RawNews(news_id=news_id, source="test", title=f"Article {age}", full_text="text",
                               content_hash=news_id.hex, url=f"https://test/{news_id}",
                               published_at=utc_now() - timedelta(days=age)))
                db.flush()
                db.add(ProcessedNews(news_id=news_id, sentiment={"overall": 0.4}, event_type="product"))
            db.flush()
            db.add(NewsEntityMapping(news_id=ids[0], entity_id="EVTEST", sentiment=-0.7))
            db.flush()
            missing = str(uuid.uuid4())  # deleted in the meantime
            wanted = replace(signal("EVTEST", -0.3), news_ids=(str(ids[1]), missing, str(ids[0])))
            found = load_evidence(db, [wanted])["EVTEST"]
        finally:
            db.rollback()
    # Newest first; the sentiment towards the company goes before the one of the whole article
    assert [(a["title"], a["sentiment"]) for a in found] == [("Article 0", -0.7), ("Article 1", 0.4)]
