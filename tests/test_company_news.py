"""News about companies in the Portfolio and Live Charts tabs, and the open work in Agent Control."""
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import delete

from src.gui.tabs import news
from src.gui.tabs.charts.callbacks.company_news import company_panel
from src.gui.tabs.control.layout import BACKFILL_PHASES, phase_options
from src.gui.tabs.portfolio.news import holdings_news, news_names
from src.gui.utils.article_list import articles_about
from src.models.data_quality import DataQualityScore
from src.models.database import SessionLocal, engine, utc_now
from src.models.entities import Entity, NewsEntityMapping
from src.models.raw_news import RawNews
from src.services.backlog import count_backlog
from src.services.portfolio_valuation import Holding


@pytest.fixture
def story():
    """Two companies: one article about both, its reprint, and an old one."""
    run = uuid.uuid4().hex[:7].upper()
    a, b = f"{run}A", f"{run}B"
    ids = [uuid.uuid4() for _ in range(3)]
    with SessionLocal() as db:
        db.add_all(Entity(entity_id=i, entity_type="company", entity_name=f"Firm {i}") for i in (a, b))
        for number, (news_id, age) in enumerate(zip(ids, (0, 0, 40), strict=True)):
            db.add(RawNews(news_id=news_id, source="test", title=f"{run} {number}", full_text="text",
                           content_hash=news_id.hex, url=f"https://test/{news_id}",
                           published_at=utc_now() - timedelta(days=age)))
        db.flush()
        for news_id in ids:
            db.add_all(NewsEntityMapping(news_id=news_id, entity_id=i, confidence=1, sentiment=mood)
                       for i, mood in ((a, 0.9), (b, 0.5)))
        db.add(DataQualityScore(news_id=ids[1], quality_score=1, validation_flags={}, duplicate_of=ids[0]))
        db.commit()
    yield run, a, b
    with SessionLocal() as db:
        db.execute(delete(DataQualityScore).where(DataQualityScore.news_id.in_(ids)))
        db.execute(delete(NewsEntityMapping).where(NewsEntityMapping.news_id.in_(ids)))
        db.execute(delete(RawNews).where(RawNews.news_id.in_(ids)))
        db.execute(delete(Entity).where(Entity.entity_id.in_([a, b])))
        db.commit()


@pytest.mark.requires_database
def test_an_article_about_two_holdings_is_listed_once_and_without_reprints(story):
    run, a, b = story
    with SessionLocal() as db:
        [row] = articles_about(db, [a, b], days=7)
        assert articles_about(db, [], days=7) == []
        assert len(articles_about(db, [a], days=60)) == 2
    assert row["title"] == f"{run} 0" and sorted(row["entities"]) == [a, b]
    assert row["sentiment"] == pytest.approx(0.7)

    def holding(symbol):
        return Holding(symbol, f"Mine {symbol}", ("A",), "Technology", "EQUITY", symbol, 1.0, date(2026, 1, 1), cost=None)

    shown = str(holdings_news([holding(a)]))
    assert f"{run} 0" in shown and f"Mine {a}" in shown and f"{run} 1" not in shown
    assert "No news about your holdings" in str(holdings_news([holding("NOTHING")]))
    panel = str(company_panel(b))
    assert f"{run} 0" in panel and "None in the last 30 days" in panel  # no prediction


@pytest.mark.requires_database
def test_the_news_feed_can_be_filtered_by_company(story, monkeypatch):
    run, a, b = story
    feed = str(news.get_news_feed(engine, search=run, entities=[b]))
    assert all(f"{run} {number}" in feed for number in range(3)) and "The newest" not in feed
    assert "No news articles match" in str(news.get_news_feed(engine, search=run, entities=["NOTHING"]))
    monkeypatch.setattr(news, "MAX_ROWS", 2)
    assert "The newest 2 articles" in str(news.get_news_feed(engine, entities=[a]))
    options = news.get_company_options.__wrapped__(engine)
    assert {"label": f"Firm {a} ({a})", "value": a} in options


def test_news_are_found_by_both_symbols_of_a_holding():
    holding = Holding("SAP.DE", "SAP SE", ("A",), "Technology", "EQUITY", "SAP", 1.0, date(2026, 1, 1), cost=None)
    assert news_names([holding]) == {"SAP.DE": "SAP SE", "SAP": "SAP SE"}


@pytest.mark.requires_database
def test_backlog_names_every_phase_that_can_be_counted(story):
    with SessionLocal() as db:
        backlog = count_backlog(db)
    assert set(backlog) == set(BACKFILL_PHASES) - {"predictions"}
    assert backlog["quality"] >= 2  # the article and the old one were never assessed


def test_phase_options_show_open_work():
    labels = {option["value"]: str(option["label"]) for option in phase_options({"quality": 1200, "content": 0})}
    assert "1,200 open" in labels["quality"] and "done" in labels["content"] and labels["predictions"] == "Predictions"
