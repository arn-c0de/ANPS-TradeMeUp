"""Surprise scores: reported earnings against the estimates of analysts."""
import uuid
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import delete, select

from scripts.run_continuous_pipeline import ContinuousPipeline
from src.agents import surprise_quantification_agent as module
from src.agents.surprise_quantification_agent import SurpriseQuantificationAgent
from src.ml.feature_engineering import FeatureEngineer
from src.models.analysis import SurpriseScore
from src.models.database import SessionLocal
from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.market_data import MarketDataProvider

NOW = datetime.now(UTC)


def _reports(*rows):
    """Reports from (days ago, estimate, reported)."""
    return pd.DataFrame(
        [{"estimate": estimate, "reported": reported} for _, estimate, reported in rows],
        index=pd.DatetimeIndex([NOW - timedelta(days=days) for days, _, _ in rows]),
    )


HISTORY = [(400, 1.0, 1.1), (300, 1.0, 0.9), (200, 1.0, 1.1), (100, 1.0, 0.9)]


def test_surprise_is_measured_against_the_usual_one_of_the_company():
    score = SurpriseQuantificationAgent()._score("n", NOW, _reports(*HISTORY, (1, 1.0, 1.3)))
    assert (score.actual, score.consensus) == (1.3, 1.0)
    assert score.surprise_normalized == pytest.approx(0.3 / pd.Series([.1, -.1, .1, -.1]).std())
    assert score.expected_reaction == "positive_strong"


@pytest.mark.parametrize("reports", [
    None,
    _reports(*HISTORY),                  # the last report is not what the article is about
    _reports(*HISTORY, (-1, 1.0, 2.0)),  # published after the article
    _reports(*HISTORY).iloc[:0],
])
def test_no_score_without_a_matching_report(reports):
    assert SurpriseQuantificationAgent()._score("n", NOW, reports) is None


def test_earnings_are_downloaded_once_and_leave_out_open_quarters(monkeypatch):
    frame = pd.DataFrame(
        {"EPS Estimate": [2.0, 1.0], "Reported EPS": [float("nan"), 1.1], "Surprise(%)": [None, 10]},
        index=pd.DatetimeIndex(["2026-05-01 16:00", "2026-02-01 16:00"], tz="America/New_York"),
    )
    calls = []

    def ticker(symbol):
        calls.append(symbol)
        return SimpleNamespace(get_earnings_dates=lambda limit: frame if symbol == "A" else None)

    monkeypatch.setattr(import_module("src.services.market_data").yf, "Ticker", ticker)
    provider = MarketDataProvider()
    for _ in range(2):
        assert provider.get_earnings("A")["reported"].to_list() == [1.1]
        assert provider.get_earnings("FUND") is None
    assert calls == ["A", "FUND"]


@pytest.mark.requires_database
def test_only_the_reporting_company_gets_the_surprise(monkeypatch):
    run = uuid.uuid4().hex[:8].upper()
    main, rival = f"{run}A", f"{run}B"
    ids = [uuid.uuid4() for _ in range(3)]
    # One company with a bystander, two companies, and an article that is too old
    mappings = [(0, main, "direct"), (0, rival, "indirect"), (1, main, "direct"),
                (1, rival, "direct"), (2, main, "direct")]
    monkeypatch.setattr(module.market_data, "get_earnings",
                        lambda ticker: _reports(*HISTORY, (1, 1.0, 1.3)) if ticker == main else None)
    with SessionLocal() as db:
        for n, i in enumerate(ids):
            db.add(RawNews(news_id=i, source=run, title="t", full_text="x", url=f"http://t/{i}",
                           content_hash=i.hex, fetched_at=NOW,
                           published_at=NOW - timedelta(days=30 if n == 2 else 0)))
        db.add_all([Entity(entity_id=e, entity_type="company", entity_name=e) for e in (main, rival)])
        db.flush()
        db.add_all([ProcessedNews(news_id=i, event_type="earnings", sentiment={}) for i in ids])
        db.add_all([NewsEntityMapping(news_id=ids[n], entity_id=e, exposure_type=x, confidence=1.0)
                    for n, e, x in mappings])
        db.commit()
    try:
        before = ContinuousPipeline._count_pending_work()["surprised"]
        SurpriseQuantificationAgent().process_batch(limit=50)
        assert ContinuousPipeline._count_pending_work()["surprised"] == before - 1
        with SessionLocal() as db:
            assert db.scalars(select(SurpriseScore.news_id).where(
                SurpriseScore.news_id.in_(ids))).all() == [ids[0]]
            found = [FeatureEngineer(db).extract_features_for_prediction(e, ids[0], NOW)["has_surprise"]
                     for e in (main, rival)]
        assert found == [1, 0]
    finally:
        with SessionLocal() as db:
            for model in (SurpriseScore, NewsEntityMapping, ProcessedNews, RawNews):
                db.execute(delete(model).where(model.news_id.in_(ids)))
            db.execute(delete(Entity).where(Entity.entity_id.in_([main, rival])))
            db.commit()
