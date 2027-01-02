"""Publication times of articles, and correlations while prices are missing."""

import uuid
from datetime import UTC, datetime, timedelta

import feedparser
import pytest
from sqlalchemy import select

from src.agents import ingestion_agent
from src.agents.correlation_analysis_agent import CorrelationAnalysisAgent, DailyClose
from src.agents.ingestion_agent import IngestionAgent, _publication_time
from src.models.database import SessionLocal, utc_now
from src.models.entities import Entity, EntityRelationship
from src.utils.news_timing import PUBLICATION_PRECISION


def _atom_article(monkeypatch, dates, source="Example"):
    content = f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>t</title><entry>
        <title>A report</title><link href="https://example.com/a"/>{dates}<summary>Text</summary></entry></feed>"""
    monkeypatch.setattr(ingestion_agent, "_fetch_feed", lambda url: feedparser.parse(content.encode()))
    [article] = IngestionAgent(None)._parse_rss_feed("https://example.com/feed", source)
    return article


def _published(monkeypatch, dates):
    return _atom_article(monkeypatch, dates).published_at


def test_atom_entry_without_publication_date_uses_its_update(monkeypatch):
    """It counted as published at the time of the download."""
    assert _published(monkeypatch, "<updated>2020-01-02T03:04:05Z</updated>") == datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)
    both = "<published>2020-01-01T00:00:00Z</published><updated>2020-01-02T03:04:05Z</updated>"
    assert _published(monkeypatch, both) == datetime(2020, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("dates", ["", "<updated>soon</updated>", "<published>2999-01-01T00:00:00Z</published>"])
def test_unknown_and_future_dates_count_as_now(monkeypatch, dates):
    assert abs(_published(monkeypatch, dates) - utc_now()) < timedelta(minutes=1)


def test_a_time_without_a_zone_is_utc():
    assert _publication_time(datetime(2020, 1, 1, 12)) == datetime(2020, 1, 1, 12, tzinfo=UTC)


@pytest.mark.parametrize(("dates", "source", "expected"), [
    ("<published>2020-01-02T03:04:05Z</published>", "Example", "timestamp"),
    ("<published>2020-01-02</published>", "Example", "date"),
    ("<published>2020-01-02T03:04:05</published>", "Example", "unknown"),
    ("<published>2020-01-02T08:00:00Z</published>", "Reuters (via Google News)", "date"),
    ("<updated>2020-01-02T03:04:05Z</updated>", "Example", "updated"),
    ("<published>2999-01-01T00:00:00Z</published>", "Example", "observed"),
    ("", "Example", "observed"),
])
def test_atom_feed_records_publication_time_provenance(monkeypatch, dates, source, expected):
    assert _atom_article(monkeypatch, dates, source).metadata[PUBLICATION_PRECISION] == expected


@pytest.mark.requires_database
def test_correlations_survive_missing_prices_of_the_other_company():
    own, compared, unpriced, forgotten = (f"T{uuid.uuid4().hex[:8].upper()}" for _ in range(4))
    now = utc_now()
    with SessionLocal() as db:
        db.add_all([Entity(entity_id=key, entity_type="company", entity_name=key)
                    for key in (own, compared, unpriced, forgotten)])
        db.flush()
        db.add_all([EntityRelationship(entity_from=own, entity_to=other, relationship_type="correlation",
                                       strength=0.9, created_at=now - age)
                    for other, age in ((compared, timedelta(days=1)), (unpriced, timedelta(days=1)),
                                       (forgotten, timedelta(days=8)))])
        db.commit()
        try:
            day = now.date() - timedelta(days=60)
            # The two series have nothing in common, so the old correlation ends
            bars = {
                own: [DailyClose(day + timedelta(days=i), 100 + i % 2) for i in range(40)],
                compared: [DailyClose(day + timedelta(days=i), 100 + i // 2 % 2) for i in range(40)],
                unpriced: [],
            }
            CorrelationAnalysisAgent().update_entity_relationships(own, bars)
            db.expire_all()
            assert db.scalars(select(EntityRelationship.entity_to).where(
                EntityRelationship.entity_from == own)).all() == [unpriced]
        finally:
            db.rollback()
            for row in db.scalars(select(EntityRelationship).where(EntityRelationship.entity_from == own)):
                db.delete(row)
            db.flush()
            for key in (own, compared, unpriced, forgotten):
                db.delete(db.get(Entity, key))
            db.commit()
