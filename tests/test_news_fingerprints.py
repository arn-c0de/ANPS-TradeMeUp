"""Known, edited, deleted and reprinted articles."""
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select

from src.agents.content_understanding_agent import ContentUnderstandingAgent
from src.agents.data_quality_agent import DataQualityAgent
from src.agents.ingestion_agent import MAX_ARTICLE_REVISIONS, IngestionAgent, NewsArticle
from src.config.settings import settings
from src.gui.tabs.databases.records import _delete_news_cascade, _get_news_page
from src.gui.tabs.news import EVENT_TYPES, get_news_feed
from src.models.data_quality import MIN_ANALYSIS_QUALITY, DataQualityScore
from src.models.database import SessionLocal, engine
from src.models.entities import Entity
from src.models.news_fingerprint import NewsFingerprint
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.news_records import (
    PROCESSING_STATES,
    delete_news,
    delete_news_analysis,
    lock_unchanged,
)
from src.utils.news_identity import StoryIndex, StoryText, content_fingerprint, url_fingerprint

TITLE = "Acme raises its outlook after a strong quarter"
BODY = (
    "Shares of Acme rose on Tuesday after the company raised its outlook for the year and "
    "reported quarterly revenue of 4.2 billion dollars, more than analysts had expected. The "
    "chief executive said demand for industrial equipment remained strong in all regions and "
    "that the order book was at the highest level in the history of the company."
)


def test_fingerprint_covers_the_title_and_ignores_formatting():
    assert content_fingerprint("A  b", "Text\u00a0x\n") == content_fingerprint("a B", "text x")
    assert content_fingerprint("Apple falls", "Read more") != content_fingerprint("Tesla falls", "Read more")
    assert content_fingerprint("a b", "c") != content_fingerprint("a", "b c")


@pytest.mark.parametrize("title, body, same", [
    (TITLE, BODY, True),
    ("Acme raises outlook after strong quarter", BODY, True),
    (TITLE, BODY.replace("remained strong", "stayed strong"), True),
    (TITLE, BODY.replace("4.2", "4.3"), False),
    (TITLE, BODY.replace("Acme", "Globex"), False),
    ("Five funds to buy now", BODY, False),
    (TITLE, "Something else happened in an unrelated market today. " * 5, False),
])
def test_same_story(title, body, same):
    a, b = StoryText(TITLE, BODY), StoryText(title, body)
    assert a.same_story(b) is b.same_story(a) is same


def test_a_shared_teaser_does_not_make_two_stories_one():
    teaser = "Read the latest analyst calls."
    assert not StoryText("Analyst upgrades Apple", teaser).same_story(
        StoryText("Analyst upgrades Nvidia", teaser))


def test_the_name_of_the_source_is_not_a_difference():
    assert StoryText(TITLE, f"{BODY} Reuters", "Reuters").same_story(StoryText(TITLE, BODY, "CNBC"))


def test_the_index_points_at_the_first_report_only():
    index = StoryIndex()
    for position, key in enumerate("abc"):
        index.add(key, (position,), StoryText(TITLE, BODY))
    index.add("empty", (9,), StoryText("", ""))
    assert [index.earlier_report(key) for key in ("a", "b", "c", "empty", "?")] == [
        None, "a", "a", None, None]


@pytest.fixture
def run():
    """A unique letters-only tag; everything stored under it is removed."""
    tag = "".join(chr(ord("a") + int(c, 16)) for c in uuid.uuid4().hex)
    yield tag
    with SessionLocal() as db:
        ids = list(db.scalars(select(RawNews.news_id).where(RawNews.url.like(f"http://test/{tag}%"))))
        db.execute(delete(Prediction).where(Prediction.entity_id == tag[:20]))
        delete_news_analysis(db, ids)
        db.execute(delete(RawNews).where(RawNews.news_id.in_(ids)))
        db.execute(delete(Entity).where(Entity.entity_id == tag[:20]))
        db.execute(delete(NewsFingerprint).where(NewsFingerprint.url_hash.in_(
            [url_fingerprint(f"http://test/{tag}{n}") for n in range(3)])))
        db.commit()


def _article(run, number=0, title=TITLE, body=BODY):
    return NewsArticle("test", f"{title} {run}", body, f"http://test/{run}{number}", datetime.now(UTC))


def _stored(db, run):
    db.expire_all()
    return list(db.scalars(
        select(RawNews).where(RawNews.url.like(f"http://test/{run}%")).order_by(RawNews.fetched_at)))


def _score(db, news_id):
    db.add(DataQualityScore(news_id=news_id, quality_score=0.9, validation_flags={}))
    db.commit()


def _is_scored(db, news_id):
    return db.scalar(select(func.count()).select_from(DataQualityScore).where(
        DataQualityScore.news_id == news_id)) == 1


@pytest.mark.requires_database
def test_a_deleted_article_is_not_fetched_again(run):
    with SessionLocal() as db:
        agent = IngestionAgent(db)
        first, second = _article(run), _article(run, 1, title="Other")
        assert agent._save_articles([first, second]) == 2
        delete_news(db, RawNews.url == first.url)
        db.commit()
        other = _stored(db, run)[0].news_id
        db.rollback()
        assert _delete_news_cascade(str(other), False)[0] == 1
        # Unchanged, changed, and moved to another URL
        again = [first, second, _article(run, body="New text"), _article(run, 2)]
        assert agent._save_articles(again) == 0
        assert _stored(db, run) == []


@pytest.mark.requires_database
def test_a_changed_article_is_analyzed_again_but_an_edited_one_is_not(run):
    with SessionLocal() as db:
        agent = IngestionAgent(db)
        assert agent._save_articles([_article(run)]) == 1
        news_id = _stored(db, run)[0].news_id
        _score(db, news_id)

        edited = BODY.replace("remained strong", "stayed strong")
        assert agent._save_articles([_article(run, body=edited)]) == 0
        assert _stored(db, run)[0].full_text == edited
        assert _is_scored(db, news_id)

        changed = BODY.replace("4.2", "1.1")
        assert agent._save_articles([_article(run, body=changed)]) == 0
        article = _stored(db, run)[0]
        assert (article.news_id, article.full_text) == (news_id, changed)
        assert article.metadata_["revision"] == 2
        assert not _is_scored(db, news_id)

        # A version that was seen before does not come back
        agent._save_articles([_article(run)])
        assert _stored(db, run)[0].full_text == changed

        for number in range(MAX_ARTICLE_REVISIONS + 2):
            agent._save_articles([_article(run, body=f"Version {number}")])
        assert _stored(db, run)[0].full_text == "Version 0"


@pytest.mark.requires_database
def test_an_article_with_a_prediction_keeps_its_text_and_analysis(run):
    with SessionLocal() as db:
        agent = IngestionAgent(db)
        agent._save_articles([_article(run)])
        news_id = _stored(db, run)[0].news_id
        _score(db, news_id)
        db.add(Entity(entity_id=run[:20], entity_type="company", entity_name="Acme"))
        db.flush()
        db.add(Prediction(
            entity_id=run[:20], horizon="1d", timestamp=datetime.now(UTC), model_version="t",
            direction_probabilities={}, expected_return={}, confidence=0.5, related_news_ids=[str(news_id)],
        ))
        db.commit()
        agent._save_articles([_article(run, body="Something else")])
        assert _stored(db, run)[0].full_text == BODY
        assert _is_scored(db, news_id)


@pytest.mark.requires_database
def test_a_reprint_is_marked_and_stays_below_the_analysis_threshold(run):
    with SessionLocal() as db:
        # The title and body carry the tag, so other rows cannot match
        body = f"{BODY} {run}"
        IngestionAgent(db)._save_articles([
            _article(run, body=body),
            _article(run, 1, body=body.replace("remained strong", "stayed strong")),
            _article(run, 2, body=body.replace("4.2", "9.9")),
        ])
        ids = {article.url[-1]: article.news_id for article in _stored(db, run)}
        agent = DataQualityAgent()
        results = {n: agent.validate_article(db, news_id) for n, news_id in ids.items()}
        assert results["1"]["duplicate_of"] == str(ids["0"])
        assert results["1"]["quality_score"] == 0.0
        assert results["0"]["duplicate_of"] is results["2"]["duplicate_of"] is None


@pytest.mark.requires_database
def test_articles_outside_the_window_are_not_compared(run):
    with SessionLocal() as db:
        old = _article(run)
        old.published_at -= DataQualityAgent.DUPLICATE_WINDOW + timedelta(days=1)
        IngestionAgent(db)._save_articles([old, _article(run, 1, title="Acme raises its outlook after strong quarter")])
        newest = _stored(db, run)[1]
        assert DataQualityAgent().validate_article(db, newest.news_id)["duplicate_of"] is None


@pytest.mark.requires_database
def test_a_reprint_is_assessed_again_once_the_original_is_gone(run):
    with SessionLocal() as db:
        body = f"{BODY} {run}"
        IngestionAgent(db)._save_articles([
            _article(run, body=body), _article(run, 1, body=body.replace("remained strong", "stayed strong")),
        ])
        original, reprint = (article.news_id for article in _stored(db, run))
        db.add(DataQualityAgent()._process_article_no_commit(db, reprint))
        db.commit()
        assert _is_scored(db, reprint)
        delete_news(db, RawNews.news_id == original)
        db.commit()
        assert not _is_scored(db, reprint)
        assert DataQualityAgent().validate_article(db, reprint)["duplicate_of"] is None


@pytest.mark.requires_database
def test_an_imported_article_without_fingerprint_is_remembered_on_deletion(run):
    with SessionLocal() as db:
        article = _article(run)
        db.add(RawNews(source="import", title="t", full_text="x", url=article.url,
                       published_at=article.published_at))
        db.commit()
        delete_news(db, RawNews.url == article.url)
        db.commit()
        assert IngestionAgent(db)._save_articles([article]) == 0


def test_the_event_filter_offers_the_types_of_the_prompt():
    prompt = Path(__file__).parents[1] / "config/prompts/content_understanding.txt"
    section = prompt.read_text(encoding="utf-8").split("Event Types:")[1].split("\n\n")[0]
    assert set(EVENT_TYPES) == set(re.findall(r"^- (\w+):", section, re.M))


@pytest.mark.requires_database
@pytest.mark.parametrize("state, quality, analysis", [
    ("waiting", None, None),
    ("waiting", 0.9, None),
    ("skipped", 0.3, None),
    ("analyzed", 0.9, {}),
    ("failed", 0.9, {"fallback": True}),
])
def test_the_news_tab_shows_the_processing_state(run, state, quality, analysis):
    with SessionLocal() as db:
        article = _article(run)
        article.published_at += timedelta(days=3650)
        IngestionAgent(db)._save_articles([article])
        news_id = _stored(db, run)[0].news_id
        if quality is not None:
            db.add(DataQualityScore(news_id=news_id, quality_score=quality, validation_flags={}))
        if analysis is not None:
            db.add(ProcessedNews(news_id=news_id, llm_metadata=analysis))
        db.commit()
        others = [s for s in PROCESSING_STATES if s != state]
        feed = str(get_news_feed(engine, search=run, states=[state]))
        assert run in feed
        assert (state.capitalize() in feed) is (state != "analyzed")
        assert "No news" in str(get_news_feed(engine, search=run, states=others))
        assert {row["news_id"]: row["state"] for row in _get_news_page(0)[0]}[str(news_id)] == state


@pytest.mark.requires_database
def test_outdated_news_is_not_sent_to_the_model(run):
    from src.agents.entity_mapping_agent import EntityMappingAgent

    with SessionLocal() as db:
        fresh, old = _article(run), _article(run, 1, title="Old")
        fresh.published_at += timedelta(days=3650)
        old.published_at -= timedelta(days=settings.max_news_age_days, minutes=1)
        IngestionAgent(db)._save_articles([fresh, old])
        ids = {article.url: article.news_id for article in _stored(db, run)}
        for news_id in ids.values():
            _score(db, news_id)

        def selected(agent, method):
            found = getattr(agent.__new__(agent), method)(db, 10_000)
            return {article.news_id for article in found} & set(ids.values())

        assert selected(ContentUnderstandingAgent, "_find_unprocessed_articles") == {ids[fresh.url]}
        assert run in str(get_news_feed(engine, search=run, states=["outdated"]))
        db.add_all([ProcessedNews(news_id=news_id) for news_id in ids.values()])
        db.commit()
        assert selected(EntityMappingAgent, "_find_articles_without_mappings") == {ids[fresh.url]}


@pytest.mark.requires_database
def test_a_duplicate_names_the_first_report(run):
    with SessionLocal() as db:
        IngestionAgent(db)._save_articles([_article(run), _article(run, 1, title="Second")])
        first, second = (article.news_id for article in _stored(db, run))
        db.add(DataQualityScore(news_id=second, quality_score=0, duplicate_of=first, validation_flags={}))
        db.commit()
        feed = str(get_news_feed(engine, search=run, states=["duplicate"]))
        assert f"First reported as: {TITLE} {run}" in feed


@pytest.mark.requires_database
def test_results_for_a_changed_or_deleted_article_are_not_stored(run, monkeypatch):
    with SessionLocal() as db:
        ingestion = IngestionAgent(db)
        ingestion._save_articles([_article(run, n, title=f"Story {'abc'[n]}") for n in range(3)])
        articles = _stored(db, run)
        db.expunge_all()
        db.commit()

        def analyze(article, *_):
            # The first call finds the other two changed and deleted
            if article.url == articles[0].url:
                ingestion._save_articles([_article(run, 1, title="Changed", body="New text")])
                delete_news(db, RawNews.news_id == articles[2].news_id)
                db.commit()
            return {"summary_short": "s", "llm_metadata": {}}

        agent = ContentUnderstandingAgent()
        agent.llm = SimpleNamespace(concurrency=1)
        monkeypatch.setattr(agent, "_find_unprocessed_articles", lambda *_: articles)
        monkeypatch.setattr(agent, "_analyze_article", analyze)
        monkeypatch.setattr(agent, "_add_embeddings", lambda _: None)
        assert agent.process_batch()["processed"] == 1
        ids = [article.news_id for article in articles]
        assert list(db.scalars(select(ProcessedNews.news_id).where(
            ProcessedNews.news_id.in_(ids)))) == ids[:1]
        assert lock_unchanged(db, articles) == {str(ids[0])}
        db.rollback()


@pytest.mark.requires_database
def test_a_short_article_that_is_analysed_counts_as_valid(run):
    agent = DataQualityAgent()
    agent.process_batch(10_000)  # leftovers of other tests
    with SessionLocal() as db:
        IngestionAgent(db)._save_articles([_article(run, body="A short teaser of a feed.")])
        news_id = _stored(db, run)[0].news_id
    stats = agent.process_batch()
    with SessionLocal() as db:
        score = db.scalar(select(DataQualityScore.quality_score).where(DataQualityScore.news_id == news_id))
    assert score >= MIN_ANALYSIS_QUALITY
    assert (stats["valid"], stats["low_quality"]) == (1, 0)
