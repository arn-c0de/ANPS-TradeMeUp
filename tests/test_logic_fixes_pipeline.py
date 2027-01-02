"""Regression tests: repeated releases, late surprises, calibration, batch sizes, API times, failed analyses."""
import uuid
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from scripts.run_continuous_pipeline import INITIAL_BATCH_SIZES, ContinuousPipeline
from src.agents import confidence_calibration_agent as calibration
from src.agents.data_quality_agent import DataQualityAgent
from src.agents.impact_scoring_agent import ImpactScoringAgent
from src.agents.ingestion_agent import IngestionAgent, NewsArticle
from src.agents.meta_strategy_agent import MetaStrategyAgent
from src.agents.surprise_quantification_agent import SurpriseQuantificationAgent
from src.agents.surprise_quantification_agent import market_data as earnings_data
from src.api.routers.predictions import get_statistics, list_predictions
from src.gui.tabs.charts.chart_data_manager import ChartDataManager, market_data
from src.models.analysis import ImpactScore, SurpriseScore
from src.models.database import SessionLocal, engine
from src.models.entities import Entity, NewsEntityMapping
from src.models.news_fingerprint import NewsFingerprint
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.system_logs import SystemLog
from src.services.entity_queries import awaits_prediction
from src.services.market_crisis import is_alarming
from src.services.news_records import delete_news_analysis
from src.services.relationship_graph import articles_of, build_graph
from src.utils import log_retention
from src.utils.news_identity import url_fingerprint
from src.utils.news_timing import OBSERVED, PUBLICATION_PRECISION
from src.utils.pipeline_control import STOP_COMPONENT, STOP_MESSAGE

NOW = datetime.now(UTC)


@pytest.fixture
def run():
    """Name of a company; everything stored about it is removed."""
    tag = f"T{uuid.uuid4().hex[:10].upper()}"
    with SessionLocal() as db:
        db.add(Entity(entity_id=tag, entity_type="company", entity_name=tag))
        db.commit()
    yield tag
    with SessionLocal() as db:
        found = db.execute(select(RawNews.news_id, RawNews.url).where(RawNews.source == tag)).all()
        ids = [news_id for news_id, _ in found]
        db.execute(delete(Prediction).where(Prediction.entity_id == tag))
        delete_news_analysis(db, ids)
        db.execute(delete(RawNews).where(RawNews.news_id.in_(ids)))
        db.execute(delete(NewsFingerprint).where(NewsFingerprint.url_hash.in_([url_fingerprint(url) for _, url in found])))
        db.execute(delete(Entity).where(Entity.entity_id == tag))
        db.commit()


def _news(db, run, sentiment=0.0, **analysis):
    news_id = uuid.uuid4()
    db.add(RawNews(news_id=news_id, source=run, title=run, full_text="text", url=f"http://test/{news_id}",
                   content_hash=news_id.hex, published_at=NOW - timedelta(hours=2), fetched_at=NOW))
    db.flush()
    db.add(ProcessedNews(news_id=news_id, event_type="earnings", sentiment={"overall": sentiment}, **analysis))
    db.add(NewsEntityMapping(news_id=news_id, entity_id=run, exposure_type="direct", confidence=0.95))
    db.commit()
    return news_id


def _prediction(run, **values):
    return Prediction(**{
        "entity_id": run, "timestamp": NOW, "created_at": NOW, "horizon": "1d", "model_version": "test", "confidence": 0.8,
        "direction_probabilities": {"up": 0.7, "flat": 0.2, "down": 0.1}, "expected_return": {"mean": 1.0}} | values)


# ----- Articles -----

@pytest.mark.requires_database
def test_a_regular_release_with_the_same_words_is_a_new_article(run):
    def release(number, days_ago, **metadata):
        return NewsArticle(run, f"Central bank statement {run}", f"Central bank statement {run}",
                           f"http://test/{run}{number}", NOW - timedelta(days=days_ago), metadata=metadata)

    with SessionLocal() as db:
        # The fingerprint of an article holds when it was fetched, here long ago
        agent = IngestionAgent(db)
        assert agent._save_articles([release(0, 90)]) == 1
        db.execute(update(NewsFingerprint).where(
            NewsFingerprint.url_hash == url_fingerprint(f"http://test/{run}0")).values(first_seen_at=NOW - timedelta(days=90)))
        db.commit()
        # A copy a day later, an undated one, the release of the next month, a copy of that
        found = [agent._save_articles([article]) for article in (
            release(1, 89), release(2, 0, **{PUBLICATION_PRECISION: OBSERVED}), release(3, 45), release(4, 44), release(3, 45))]
        assert found == [0, 0, 1, 0, 0]

        quality = DataQualityAgent()
        first, second = db.scalars(select(RawNews).where(RawNews.source == run).order_by(RawNews.published_at)).all()
        other = quality._check_duplicate_by_hash(db, second.content_hash, str(second.news_id), second.published_at)
        assert other is None
        second.published_at = first.published_at + timedelta(days=1)
        db.flush()
        other = quality._check_duplicate_by_hash(db, second.content_hash, str(second.news_id), second.published_at)
        assert other == str(first.news_id)
        db.rollback()


# ----- Surprises -----

@pytest.mark.requires_database
@pytest.mark.parametrize("predicted", [False, True])
def test_a_late_result_repeats_the_impact(run, predicted, monkeypatch):
    days = pd.DatetimeIndex([NOW - timedelta(days=90 * n, hours=3) for n in (5, 4, 3, 2, 1, 0)])
    reports = pd.DataFrame({"estimate": [1.0] * 6, "reported": [1.02, 0.98, 1.02, 0.98, 1.02, 1.5]}, index=days)
    with SessionLocal() as db:
        news_id = _news(db, run)
    results = []
    for known in (None, reports):
        monkeypatch.setattr(earnings_data, "get_earnings", lambda ticker, known=known: known if ticker == run else None)
        SurpriseQuantificationAgent().process_batch(1000)
        ImpactScoringAgent().process_batch(1000)
        with SessionLocal() as db:
            impact = db.scalars(select(ImpactScore).where(ImpactScore.news_id == news_id)).one()
            results.append((impact.impact_breakdown["surprise_factor"], db.scalar(
                select(func.count()).select_from(ImpactScore).where(
                    ImpactScore.news_id == news_id, *awaits_prediction(NOW - timedelta(days=7))))))
            if predicted and known is None:
                db.add(_prediction(run, related_news_ids=[str(news_id)]))
                db.commit()
    assert results == [(1.0, 0), (1.0, 0) if predicted else (2.0, 1)]


@pytest.mark.requires_database
@pytest.mark.parametrize("surprise, waiting", [(0.0, 0), (0.3, 1)])
def test_a_result_as_expected_gives_no_direction(run, surprise, waiting):
    with SessionLocal() as db:
        news_id = _news(db, run)
        db.add(SurpriseScore(news_id=news_id, metric="eps", surprise_normalized=surprise))
        db.add(ImpactScore(news_id=news_id, entity_id=run, impact_score=0.9, created_at=NOW,
                           impact_breakdown={"entity_sentiment": 0.0, "surprise_factor": 0.8}))
        db.commit()
        assert db.scalar(select(func.count()).select_from(ImpactScore).where(
            ImpactScore.news_id == news_id, *awaits_prediction(NOW - timedelta(days=7)))) == waiting


# ----- Calibration -----

def _outcomes(count, different_days):
    return [SimpleNamespace(
        entity_id="A", horizon="1d", created_at=NOW - timedelta(days=n if different_days else 0), confidence=0.8,
        direction_probabilities={"up": 0.8, "flat": 0.1, "down": 0.1}, expected_return={"mean": 1.0, "flat_band": 0.1},
        actual_return=-2.0) for n in range(count)]


def test_many_articles_on_one_event_are_one_observation(monkeypatch):
    agent = calibration.ConfidenceCalibrationAgent()
    monkeypatch.setattr(calibration, "predictions_with_outcomes", lambda *args: _outcomes(30, False))
    assert agent._score_recent_predictions(None, 90) is None
    monkeypatch.setattr(calibration, "predictions_with_outcomes", lambda *args: _outcomes(30, True))
    scored = agent._score_recent_predictions(None, 90)
    assert len(scored) == 30
    assert agent.calibrate_confidence(0.8, calibration=agent._summarize_calibration(scored)) == pytest.approx(0.32)


@pytest.mark.requires_database
def test_an_ensemble_is_calibrated_when_it_is_made(run):
    with SessionLocal() as db:
        db.add_all([_prediction(run, model_version=f"test{n}") for n in range(3)])
        db.commit()
    ensemble = MetaStrategyAgent().create_ensemble_prediction(run, weights={}, calibrate=lambda value: value / 2)
    assert ensemble.calibrated_confidence == pytest.approx(ensemble.confidence / 2)


# ----- Pipeline and API -----

def test_slow_rounds_do_not_shrink_phases_that_need_everything():
    pipeline = SimpleNamespace(batch_sizes=dict(INITIAL_BATCH_SIZES), consecutive_errors=0)
    for _ in range(20):
        ContinuousPipeline._adjust_batch_sizes(pipeline, 10_000)
    assert pipeline.batch_sizes["content"] < INITIAL_BATCH_SIZES["content"]
    assert {key: pipeline.batch_sizes[key] for key in ("correlation", "scenarios")} == {
        key: INITIAL_BATCH_SIZES[key] for key in ("correlation", "scenarios")}


@pytest.mark.requires_database
def test_the_api_dates_a_prediction_by_when_it_was_made(run):
    with SessionLocal() as db:
        before = get_statistics(db)["predictions_last_24h"]
        db.add(_prediction(run, timestamp=NOW - timedelta(hours=30)))
        db.commit()
        assert get_statistics(db)["predictions_last_24h"] == before + 1
        found = list_predictions(entity_id=run, min_confidence=0.0, horizon=None, start_date=NOW - timedelta(hours=1),
                                 end_date=None, limit=5, db=db)
        assert [prediction.timestamp for prediction in found] == [NOW]


@pytest.mark.requires_database
def test_the_row_limit_keeps_a_stop_request(monkeypatch):
    monkeypatch.setattr(log_retention, "MAX_SYSTEM_LOG_ROWS", 0)
    with engine.connect() as connection:
        transaction = connection.begin()  # rolled back: this deletes all logs
        bound = partial(Session, connection, join_transaction_mode="create_savepoint")
        monkeypatch.setattr("src.models.database.SessionLocal", bound)
        with bound() as db:
            db.add_all([SystemLog(message=STOP_MESSAGE, level="INFO", source="test", component=STOP_COMPONENT),
                        SystemLog(message="text", level="INFO", source="test")])
            db.commit()
            log_retention.prune_system_logs()
            kept = db.scalars(select(SystemLog.message).where(SystemLog.source == "test")).all()
        transaction.rollback()
    assert kept == [STOP_MESSAGE]


# ----- Displays -----

@pytest.mark.requires_database
def test_a_failed_analysis_is_no_neutral_mood_in_the_graph(run):
    with SessionLocal() as db:
        _news(db, run, 0.8)
        for _ in range(2):
            _news(db, run, llm_metadata={"fallback": True})
        node = next(node for node in build_graph(db, 7)["nodes"] if node["id"] == run)
        assert (node["sentiment"], node["mentions"]) == (0.8, 3)
        assert sorted(str(row["sentiment"]) for row in articles_of(db, run, 7)) == ["0.8", "None", "None"]


def test_bars_without_a_close_do_not_fill_a_gap(monkeypatch):
    days = pd.date_range(end=pd.Timestamp.now(tz="UTC").normalize(), periods=10)
    bars = pd.DataFrame({name: [float(n) for n in range(10)] for name in ("Open", "High", "Low", "Close", "Volume")}, index=days)
    bars.iloc[4, 3] = float("nan")
    monkeypatch.setattr(market_data, "get_historical_data", lambda *args, **kwargs: bars)
    merged = ChartDataManager().close_gap("A", "1d", bars.iloc[:3], bars.iloc[7:])
    assert list(merged.index) == [day for n, day in enumerate(days) if n < 7 and n != 4]


@pytest.mark.parametrize("title, expected", [
    ("Truce ends in Yemen war", True), ("Ceasefire ends in Ukraine war, missiles hit Kyiv", True),
    ("Ceasefire ended hopes of war ending", True), ("Ceasefire ends as war resumes", True),
    ("Ceasefire ends 12-day war", False), ("Truce ends the long-running war", False),
    ("Ceasefire ends the war in Gaza", False), ("Ceasefire ended two years of war", False),
    ("Russian strikes on Sunday kill 12 in Kyiv", True), ("US strikes on Monday hit Houthi sites", True),
    ("Israeli strike on Friday kills commander", True), ("Strikes on Iran continue", True),
    ("Teachers strike against Chicago schools", False), ("Union strike against Boeing enters third week", False),
    ("Nurses go on strike on Christmas", False), ("Rail strike on Monday halts trains", False)])
def test_ends_of_a_truce_and_strikes_of_workers(title, expected):
    assert is_alarming(title, None) is expected


def test_a_quote_does_not_get_younger_when_the_clocks_go_back(monkeypatch):
    """The age comes from UTC: by local time, an hour passes twice in that night."""
    monkeypatch.setitem(market_data.cache, "CLOCK", {"price": 1.0, "timestamp": datetime.now(UTC) - timedelta(minutes=30)})
    assert market_data._get_cached_data("CLOCK", max_age=3600) and not market_data._get_cached_data("CLOCK", max_age=60)
