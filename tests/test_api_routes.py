from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.api.main import app
from src.config.settings import settings
from src.models.data_quality import DataQualityScore
from src.models.database import SessionLocal, get_db
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews


@pytest.fixture
def client(monkeypatch):
    with SessionLocal() as db:
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
        with TestClient(app, base_url="http://localhost") as test_client:
            yield test_client, db


@pytest.mark.parametrize(("path", "params"), [
    ("/entities/", {"entity_type": "x" * 21}),
    ("/entities/too\x00short", {}),
    ("/news/", {"source": "a\x00b"}),
    ("/news/", {"event_type": "x" * 51}),
    ("/predictions/", {"entity_id": "x" * 51}),
    ("/predictions/", {"horizon": "a\x00b"}),
    ("/news/", {"start_date": "2026-03-02", "end_date": "2026-03-01"}),
    ("/predictions/", {"start_date": "2026-02-29", "end_date": "2026-03-01"}),
])
def test_invalid_filters_are_rejected_before_querying(monkeypatch, path, params):
    monkeypatch.setitem(app.dependency_overrides, get_db, object)
    test_client = TestClient(app, base_url="http://localhost")
    response = test_client.get(settings.api_v1_prefix + quote(path), params=params)
    assert response.status_code == 422


@pytest.mark.requires_database
def test_news_list_escapes_source_and_distinguishes_midnight_from_a_date(client):
    test_client, db = client
    tag = uuid4().hex
    midnight = datetime(2026, 3, 1, tzinfo=UTC)
    rows = [
        RawNews(
            source=tag + source, title=title, full_text="Article body",
            url=f"https://example.test/{tag}/{title}", published_at=timestamp,
        )
        for source, title, timestamp in [
            ("_%", "early", midnight - timedelta(hours=1)),
            ("_%", "late", midnight + timedelta(hours=12)),
            ("ab", "unmatched", midnight - timedelta(hours=1)),
        ]
    ]
    db.add_all(rows)
    db.flush()
    db.add(DataQualityScore(news_id=rows[0].news_id, quality_score=0.9, validation_flags={}))
    db.add(ProcessedNews(news_id=rows[0].news_id, event_type="earnings", sentiment={"overall": 0.1}))
    db.flush()

    url = settings.api_v1_prefix + "/news/"
    params = {"source": tag + "_%", "min_quality": 0}
    response = test_client.get(url, params={**params, "end_date": "2026-03-01"})
    assert response.status_code == 200
    late, early = response.json()
    assert late["title"] == "late" and late["sentiment"] is None
    assert early["title"] == "early"
    assert early["quality_score"] == 0.9
    assert early["event_type"] == "earnings"

    response = test_client.get(url, params={**params, "end_date": "2026-03-01T00:00:00Z"})
    assert response.json() == [early]
    response = test_client.get(url, params={**params, "end_date": "2026-03-01T00:00:00+02:00"})
    assert response.json() == []


@pytest.mark.requires_database
def test_prediction_list_and_summary_handle_existing_data(client):
    test_client, db = client
    tag = uuid4().hex
    entity = Entity(entity_id=tag, entity_type="company", entity_name="Test company")
    db.add(entity)
    db.flush()
    url = settings.api_v1_prefix + "/predictions/"
    baseline = test_client.get(url + "statistics/summary").json()

    timestamp = datetime(2026, 3, 1, tzinfo=UTC)
    db.add_all([
        Prediction(entity_id=tag, timestamp=timestamp, horizon="1d",
                   direction_probabilities={"up": 10**400}, expected_return={"mean": 0.01},
                   confidence=float("nan"), model_version="test"),
        Prediction(entity_id=tag, timestamp=timestamp + timedelta(hours=1), horizon="1d",
                   direction_probabilities='{"down": 1.0}', expected_return='{"mean": -0.02}',
                   confidence=0.75, model_version="test"),
    ])
    db.flush()
    params = {"entity_id": tag, "start_date": "2026-03-01T01:00:00Z"}
    response = test_client.get(url, params=params)
    assert response.status_code == 200
    prediction, = response.json()
    assert prediction["entity_name"] == entity.entity_name
    assert prediction["direction_probabilities"] == {"down": 1.0}
    assert prediction["expected_return"] == {"mean": -0.02}

    response = test_client.get(url + "statistics/summary")
    assert response.status_code == 200
    summary = response.json()
    assert summary["total_predictions"] == baseline["total_predictions"] + 2
    assert summary["bullish_predictions"] == baseline["bullish_predictions"] + 1
    assert summary["bearish_predictions"] == baseline["bearish_predictions"] + 1
    assert 0.0 <= summary["average_confidence"] <= 1.0
