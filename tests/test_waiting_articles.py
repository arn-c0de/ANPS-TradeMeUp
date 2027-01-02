"""An article that waits for its prediction gets older meanwhile."""

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from src.agents.prediction_agent import PredictionAgent
from src.ml.feature_engineering import FeatureEngineer
from src.models.analysis import ImpactScore
from src.models.database import SessionLocal, utc_now
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.market_data import MarketDataProvider


def test_age_counts_from_the_publication_to_the_prediction():
    now = utc_now()
    impact = SimpleNamespace(impact_breakdown={"news_age_hours": 2.0}, created_at=now - timedelta(hours=30))
    engineer = FeatureEngineer(None)
    assert engineer._news_age_hours(impact, now) == pytest.approx(32.0)
    assert engineer._news_age_hours(impact, impact.created_at) == 2.0  # training: nothing waited
    assert engineer._news_age_hours(impact, now + timedelta(days=30)) == FeatureEngineer.MAX_NEWS_AGE_HOURS


def test_unknown_age_stays_unknown():
    now = utc_now()
    impact = SimpleNamespace(impact_breakdown={}, created_at=now - timedelta(hours=30))
    assert FeatureEngineer(None)._news_age_hours(impact, now) == 0.0


@pytest.mark.requires_database
def test_a_backlog_weakens_the_prediction(monkeypatch):
    """Both articles were scored an hour after publication, one of them long ago."""
    for name in ("get_historical_data", "get_live_price"):
        monkeypatch.setattr(MarketDataProvider, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(PredictionAgent, "_load_model", lambda self, horizon: None)
    now, ids = utc_now(), {}
    with SessionLocal() as db:
        for waited in (0, 30):
            entity_id, news_id = f"T{uuid.uuid4().hex[:8].upper()}", uuid.uuid4()
            ids[waited] = entity_id, news_id
            published = now - timedelta(hours=waited + 1)
            db.add_all([
                Entity(entity_id=entity_id, entity_type="company", entity_name=entity_id),
                RawNews(news_id=news_id, source="Test", title="t", full_text="t", published_at=published,
                        url=f"https://example.com/{news_id}", content_hash=news_id.hex, fetched_at=published)])
            db.flush()
            db.add_all([
                ProcessedNews(news_id=news_id, sentiment={"overall": 0.8, "confidence": 0.9}, event_type="other",
                              processing_timestamp=published),
                NewsEntityMapping(news_id=news_id, entity_id=entity_id, exposure_type="direct", confidence=0.9,
                                  sentiment=0.8),
                ImpactScore(news_id=news_id, entity_id=entity_id, impact_score=0.8, confidence=0.8,
                            impact_breakdown={"news_age_hours": 1.0, "entity_sentiment": 0.8},
                            created_at=now - timedelta(hours=waited))])
        db.commit()
        entities, news = zip(*ids.values(), strict=True)
        try:
            PredictionAgent().process_batch(limit=50)
            mean = {
                waited: db.scalar(select(Prediction).where(
                    Prediction.entity_id == entity_id, Prediction.horizon == "5d")).expected_return["mean"]
                for waited, (entity_id, _) in ids.items()}
            assert 0 < mean[30] == pytest.approx(mean[0] * 0.5 ** (30 / 14), rel=0.01)
        finally:
            db.rollback()
            for model, column, keys in (
                (Prediction, Prediction.entity_id, entities), (ImpactScore, ImpactScore.news_id, news),
                (NewsEntityMapping, NewsEntityMapping.news_id, news), (ProcessedNews, ProcessedNews.news_id, news),
                (RawNews, RawNews.news_id, news), (Entity, Entity.entity_id, entities),
            ):
                for row in db.scalars(select(model).where(column.in_(keys))):
                    db.delete(row)
                db.flush()
            db.commit()
