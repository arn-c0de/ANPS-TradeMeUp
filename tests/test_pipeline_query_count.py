"""The batch phases must not query once per row."""
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
from sqlalchemy import delete, event, select

from src.agents.data_quality_agent import DataQualityAgent
from src.agents.impact_scoring_agent import ImpactScoringAgent
from src.agents.prediction_agent import PredictionAgent
from src.agents.regime_detection_agent import RegimeDetectionAgent
from src.models.analysis import ImpactScore
from src.models.database import SessionLocal, engine
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.auto_prediction_processor import AutoPredictionProcessor
from src.services.market_data import market_data

ARTICLES = 6
ENTITIES = 3


@contextmanager
def count_selects(table):
    """Collect the SELECT statements that read from ``table``."""
    statements = []

    def record(_conn, _cursor, statement, *_):
        if statement.lstrip().startswith("SELECT") and f"FROM {table}" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.fixture
def mapped_articles():
    run = uuid.uuid4().hex[:8].upper()
    tickers = [f"{run}{i}" for i in range(ENTITIES)]
    ids = [uuid.uuid4() for _ in range(ARTICLES)]
    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.add_all([Entity(entity_id=t, entity_type="company", entity_name=t) for t in tickers])
        db.add_all([
            RawNews(news_id=i, source="Reuters", title=run, full_text="x", url=f"http://test/{i}",
                    content_hash=i.hex, published_at=now, fetched_at=now) for i in ids
        ])
        db.flush()
        db.add_all([
            ProcessedNews(news_id=i, event_type="crisis", confidence=0.9,
                          sentiment={"overall": 0.8, "confidence": 0.9}) for i in ids
        ])
        db.add_all([NewsEntityMapping(news_id=i, entity_id=t, exposure_type="direct", confidence=0.9)
                    for i in ids for t in tickers])
        db.commit()
    yield SimpleNamespace(ids=ids, tickers=tickers)
    with SessionLocal() as db:
        db.execute(delete(Prediction).where(Prediction.entity_id.in_(tickers)))
        for model in (ImpactScore, NewsEntityMapping, ProcessedNews, RawNews):
            db.execute(delete(model).where(model.news_id.in_(ids)))
        db.execute(delete(Entity).where(Entity.entity_id.in_(tickers)))
        db.commit()


@pytest.mark.requires_database
def test_impact_and_prediction_batches_load_their_rows_at_once(mapped_articles, monkeypatch):
    agent = ImpactScoringAgent()
    monkeypatch.setattr(
        agent, "_find_articles_without_impact", lambda *_: [(i,) for i in mapped_articles.ids]
    )
    with count_selects("processed_news") as processed, count_selects("entities") as entities, \
            count_selects("market_regimes") as regimes:
        stats = agent.process_batch()
    assert stats["total_scores"] == ARTICLES * ENTITIES
    assert (len(processed), len(entities), len(regimes)) == (1, 1, 1)

    predictor = PredictionAgent()
    predictor.models = {}
    monkeypatch.setattr(market_data, "get_live_price", lambda _: None)
    monkeypatch.setattr(market_data, "get_historical_data", lambda *_, **__: None)
    monkeypatch.setattr(predictor, "_find_impact_without_predictions", lambda db, _: list(
        db.scalars(select(ImpactScore).where(ImpactScore.news_id.in_(mapped_articles.ids)))
    ))
    with count_selects("processed_news") as processed, count_selects("entities") as entities:
        stats = predictor.process_batch()
    assert stats["predictions_created"] == ARTICLES * ENTITIES * len(predictor.horizons)
    assert (len(processed), len(entities)) == (1, 1)


def test_auto_processing_keeps_rows_loaded_and_restores_the_session(monkeypatch):
    processor = AutoPredictionProcessor()
    predictions = [
        SimpleNamespace(prediction_id=n, entity=SimpleNamespace(entity_id="E", entity_name="E"), horizon="1d", outcome=[])
        for n in (1, 2)
    ]
    db = MagicMock(expire_on_commit=True)
    found = MagicMock()
    found.unique.return_value.all.return_value = predictions
    db.scalars.side_effect = [found, [1]]  # prediction 1 already has a simulation
    outcomes, simulations = [], []
    monkeypatch.setattr(processor, "_create_outcome", lambda session, pred, *_: outcomes.append(
        (pred.prediction_id, session.expire_on_commit)
    ))
    monkeypatch.setattr(
        processor, "_create_simulation", lambda _, pred, *__: simulations.append(pred.prediction_id)
    )
    warmed = []
    monkeypatch.setattr(processor.performance_service.market_data, "warm_up", lambda symbols: warmed.extend(symbols))
    processor.process_new_predictions(db)
    assert set(warmed) == {"E"}
    assert outcomes == [(1, False), (2, False)]
    assert simulations == [2]
    assert db.expire_on_commit is True


def test_language_is_detected_once_per_article(monkeypatch):
    agent = DataQualityAgent()
    calls = []
    monkeypatch.setattr(agent, "_detect_language", lambda text: calls.append(text) or ("en", 0.9))
    article = SimpleNamespace(
        news_id="n", source="Reuters", title="A long title", full_text="word " * 100,
        url="http://x", content_hash="h", published_at=datetime.now(UTC),
    )
    db = MagicMock()
    db.get.return_value = article
    db.scalar.return_value = None
    assert agent.validate_article(db, "n")["validation_flags"]["language_ok"]
    assert len(calls) == 1


def test_regime_uses_the_shared_market_data(monkeypatch):
    frame = pd.DataFrame({"Close": [100.0 + day for day in range(252)]})
    requested = []
    monkeypatch.setattr(
        "src.agents.regime_detection_agent.market_data_provider.get_historical_data",
        lambda symbol, period: requested.append(symbol) or frame,
    )
    assert RegimeDetectionAgent(MagicMock())._fetch_market_data()["spy_price"] == 351.0
    assert requested == ["SPY", "^VIX"]
