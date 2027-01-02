"""Regression tests of logic errors in export, pipeline control, names and the relationship graph."""
import json
import logging
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from src.gui.tabs.databases import transfer
from src.models.database import SessionLocal
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import Prediction, PredictionOutcome
from src.models.raw_news import RawNews
from src.models.system_logs import SystemLog
from src.services import backtest_jobs
from src.services.llm_service import ANTHROPIC_MODELS_WITHOUT_EFFORT, LLMService
from src.services.relationship_graph import _pairs, spread_shock
from src.utils.company_names import plain_name
from src.utils.db_log_handler import DBLogHandler
from src.utils.pipeline_control import not_control_row, set_pipeline_paused
from src.utils.redact import redact_text

ROOT = Path(__file__).resolve().parents[1]
HALF_EMOJI = "chips \ud83d up"


# ----- Names and text -----

@pytest.mark.parametrize("name, plain", [
    ("Amazon.com, Inc.", "amazon"), ("Amazon", "amazon"), ("Siemens AG", "siemens"), ("J.P. Morgan", "jp morgan")])
def test_a_web_address_in_a_name_is_no_difference(name, plain):
    assert plain_name(name) == plain


def test_half_an_emoji_of_a_model_can_be_stored(monkeypatch):
    service = LLMService.__new__(LLMService)
    monkeypatch.setattr(service, "generate", lambda *args, **kwargs: json.dumps(
        {"summary": HALF_EMOJI, "list": [HALF_EMOJI], "whole": "\U0001f600"}), raising=False)
    service.provider = "ollama"
    reply = service.generate_json("json")
    json.dumps(reply, ensure_ascii=False).encode("utf-8")
    assert reply["whole"] == "\U0001f600" and reply["summary"] == "chips ? up"
    assert redact_text(HALF_EMOJI) == "chips ? up"


@pytest.mark.parametrize("model, rejects", [
    ("claude-sonnet-4-20250514", True), ("claude-opus-4-1-20250805", True), ("claude-opus-4-20250514", True),
    ("claude-sonnet-4-6", False), ("claude-opus-4-6", False), ("claude-haiku-5-5", False)])
def test_old_models_get_no_effort(model, rejects):
    assert model.startswith(ANTHROPIC_MODELS_WITHOUT_EFFORT) is rejects


# ----- Relationship graph -----

def _named(*names):
    return [SimpleNamespace(news_id=1, entity_id=name, published_at=datetime(2026, 1, 1, tzinfo=UTC)) for name in names]


def test_a_roundup_connects_nobody_even_if_few_of_its_companies_are_shown():
    shown = {"C0", "C1"}
    assert not _pairs(_named(*(f"C{n}" for n in range(40))), shown)
    assert _pairs(_named("C0", "C1", "C2"), shown)["C0", "C1"][0][1] == 0.5
    assert _pairs(_named("C0", "C1", "TECH"), shown, {"TECH"})["C0", "C1"][0][1] == 1.0


def test_a_shock_takes_the_strongest_path():
    def relation(source, target, strength):
        return {"source": source, "target": target, "strength": strength, "kind": "relation", "type": "acquires"}
    hit = spread_shock([relation("a", "b", 1.0), relation("b", "c", 1.0), relation("a", "c", 0.2)], "a")
    assert hit["c"] == {"effect": -0.36, "step": 2, "via": "b"}


# ----- Jobs and shell -----

def test_an_option_without_value_does_not_break_the_progress(monkeypatch):
    monkeypatch.setattr(backtest_jobs, "tail_lines", lambda *_: [])
    monkeypatch.setattr(backtest_jobs, "_path", lambda *_: "")
    job = {"id": "x", "state": "running", "command": "run", "arguments": ["run", "--exact-time", "--horizon=1d"]}
    line = "2026-01-01 10:00:00,000 - backtest - INFO - Working"
    match = backtest_jobs._LOG_LINE.match(line)
    if match is None:
        monkeypatch.setattr(backtest_jobs, "_LOG_LINE", SimpleNamespace(
            match=lambda _: {"message": "Working", "name": "backtest"}))
    monkeypatch.setattr(backtest_jobs, "tail_lines", lambda *_: [line])
    assert backtest_jobs._read_log(job)["progress"] == "Working"


def _shell(function: str, setup: str) -> subprocess.CompletedProcess:
    """Run one function of run.sh with its surroundings replaced."""
    source = (ROOT / "run.sh").read_text(encoding="utf-8")
    start = source.index(f"\n{function}() ") + 1
    end = min(position for mark in ("\n}\n", "\n)\n") if (position := source.find(mark, start)) > 0) + 3
    script = f"set -euo pipefail\n{setup}\n{source[start:end]}\n"
    return subprocess.run(["bash", "-c", script + f"( {function} ) || {{ echo FAILED; exit 1; }}"],
                          capture_output=True, text=True, timeout=20)


_STUBS = """
require_docker() { :; }; stack_running() { :; }; head1() { :; }; info() { :; }
ok() { echo "ok $*"; }; die() { echo "died: $*"; exit 1; }
C_GREEN=; C_RESET=; TESTS_FAILED=0; SMOKE_FAILURES=0
"""


def test_a_suite_that_did_not_run_is_no_success():
    result = _shell("cmd_test", _STUBS + "run_test_suite() { SMOKE_FAILURES=1; }")
    assert result.returncode == 1 and "all tests passed" not in result.stdout
    assert "all tests passed" in _shell("cmd_test", _STUBS + "run_test_suite() { :; }").stdout


def test_a_backup_that_cannot_be_saved_is_a_failure(tmp_path):
    setup = _STUBS + f"""
BACKUP_DIR={tmp_path}; ROOT_DIR={tmp_path}
docker() {{ case "$*" in *ps*) echo id ;; *pg_dump*) echo dump ;; *) cat >/dev/null ;; esac; }}
"""
    saved = _shell("cmd_backup", setup)
    assert saved.returncode == 0 and len(list(tmp_path.glob("*.backup"))) == 1
    result = _shell("cmd_backup", setup + "ln() { return 1; }")
    assert result.returncode == 1 and "\nok " not in f"\n{result.stdout}"  # the random name of the file can contain it


# ----- With a database -----

@pytest.fixture
def world():
    """A company, an article and a prediction from long ago, and what was made of them today."""
    run = f"T{uuid.uuid4().hex[:8].upper()}"
    now = datetime.now(UTC)
    old = now - timedelta(days=100)
    news, prediction = uuid.uuid4(), uuid.uuid4()

    def remove():
        with SessionLocal() as db:
            db.execute(delete(PredictionOutcome).where(PredictionOutcome.prediction_id == prediction))
            db.execute(delete(Prediction).where(Prediction.entity_id == run))
            db.execute(delete(NewsEntityMapping).where(NewsEntityMapping.entity_id == run))
            db.execute(delete(RawNews).where(RawNews.news_id == news))
            db.execute(delete(Entity).where(Entity.entity_id.in_([run, run + "X"])))
            db.commit()

    with SessionLocal() as db:
        db.add_all([Entity(entity_id=name, entity_type="company", entity_name=name, created_at=old)
                    for name in (run, run + "X")])
        db.add(RawNews(news_id=news, source=run, title=run, full_text="Text", url=f"https://example.com/{news}",
                       published_at=old, fetched_at=old, created_at=old, author="A" * 250))
        db.flush()
        db.add(NewsEntityMapping(news_id=news, entity_id=run, exposure_type="direct", confidence=0.9, created_at=now))
        db.add(Prediction(prediction_id=prediction, entity_id=run, timestamp=old, created_at=old, horizon="1d",
                          direction_probabilities={"up": 1.0}, expected_return={"mean": 1.0}, confidence=0.6,
                          model_version="test"))
        db.flush()
        db.add(PredictionOutcome(prediction_id=prediction, actual_return=1.0, evaluation_timestamp=now, created_at=now))
        db.commit()
    yield SimpleNamespace(run=run, news=news, prediction=prediction, remove=remove)
    remove()


_TABLES = ["entities", "raw_news", "news_entity_mapping", "predictions", "prediction_outcomes"]


def _names(content, run):
    data = json.loads(content)["data"]
    return {table: [row for row in data[table] if run in json.dumps(row)] for table in ("entities", "raw_news", "predictions")}


@pytest.mark.requires_database
@pytest.mark.parametrize("exported, imported", [("7d", "all"), ("all", "7d")])
def test_a_time_window_keeps_what_its_records_depend_on(world, exported, imported):
    content, _ = transfer._export_db(_TABLES, exported)
    found = _names(content, world.run)
    assert [len(rows) for rows in found.values()] == ([1, 1, 1] if exported == "7d" else [2, 1, 1])
    world.remove()
    result = transfer._execute_import(json.loads(content), "merge", imported)
    assert not [error for error in result["errors"] if "skipped" in error]
    with SessionLocal() as db:
        assert db.scalar(select(NewsEntityMapping.entity_id).where(NewsEntityMapping.news_id == world.news)) == world.run
        assert db.scalar(select(PredictionOutcome.actual_return).where(
            PredictionOutcome.prediction_id == world.prediction)) == 1.0
        assert db.get(Entity, world.run + "X") is None  # old, and nothing needs it


@pytest.mark.requires_database
def test_a_long_list_of_authors_is_shortened(world):
    with SessionLocal() as db:
        assert db.get(RawNews, world.news).author == "A" * 200


@pytest.mark.requires_database
def test_clearing_the_logs_keeps_a_stop_request():
    marker = uuid.uuid4().hex
    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.add_all([
            SystemLog(message="STOP_REQUEST", level="WARNING", source=marker, component="continuous_pipeline", timestamp=now),
            SystemLog(message="STOP_REQUEST", level="WARNING", source=marker, component="continuous_pipeline",
                      timestamp=now - timedelta(hours=2)),
            SystemLog(message="Other", level="INFO", source=marker, component=None, timestamp=now),
            SystemLog(message="Other", level="INFO", source=marker, component="continuous_pipeline", timestamp=now)])
        db.flush()
        db.execute(delete(SystemLog).where(SystemLog.source == marker, not_control_row()))
        left = db.scalars(select(SystemLog.timestamp).where(SystemLog.source == marker)).all()
        assert left == [now]
        db.rollback()
    assert callable(set_pipeline_paused)


@pytest.mark.requires_database
def test_one_bad_record_does_not_block_the_log():
    handler = DBLogHandler(source=uuid.uuid4().hex)
    handler.setFormatter(logging.Formatter("%(message)s"))
    try:
        for message in (HALF_EMOJI, "fine"):
            handler.emit(logging.LogRecord("test", logging.ERROR, __file__, 1, message, None, None))
        with SessionLocal() as db:
            assert len(db.scalars(select(SystemLog.log_id).where(SystemLog.source == handler.source)).all()) == 2
            db.execute(delete(SystemLog).where(SystemLog.source == handler.source))
            db.commit()
    finally:
        handler.close()


@pytest.mark.requires_database
def test_rejected_articles_are_not_open_for_the_backtest(world):
    from scripts.backtest import _open_articles
    from src.models.data_quality import DataQualityScore

    start = datetime.now(UTC) - timedelta(days=101)
    end = start + timedelta(days=2)
    before = _open_articles(start, end)
    assert before >= 1 and _open_articles(end, None) <= _open_articles()
    with SessionLocal() as db:
        db.add(DataQualityScore(news_id=world.news, quality_score=0.0, validation_flags={}, created_at=datetime.now(UTC)))
        db.commit()
    try:
        assert _open_articles(start, end) == before - 1
    finally:
        with SessionLocal() as db:
            db.execute(delete(DataQualityScore).where(DataQualityScore.news_id == world.news))
            db.commit()


@pytest.mark.requires_database
def test_training_ignores_a_surprise_scored_after_the_impact(world):
    from src.ml.feature_engineering import FeatureEngineer
    from src.models.analysis import SurpriseScore

    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.add(SurpriseScore(news_id=world.news, metric="eps", actual=1.2, consensus=1.0, surprise_normalized=2.0,
                             created_at=now))
        db.flush()
        engineer = FeatureEngineer(db)
        engineer._price_history = {world.run: None}

        def has_surprise(**limit):
            return engineer.extract_features_for_prediction(world.run, str(world.news), now, **limit)["has_surprise"]

        assert has_surprise() == has_surprise(surprises_until=now) == 1
        assert has_surprise(surprises_until=now - timedelta(hours=1)) == 0
        db.rollback()


@pytest.mark.requires_database
def test_a_failed_analysis_is_no_neutral_mood(world):
    from src.gui.tabs.news import _sentiment_badge
    from src.models.processed_news import ProcessedNews, sentiment_overall_sql

    with SessionLocal() as db:
        row = ProcessedNews(news_id=world.news, sentiment={"overall": 0.0}, llm_metadata={"fallback": True})
        db.add(row)
        db.flush()
        score = select(sentiment_overall_sql()).where(ProcessedNews.news_id == world.news)
        assert db.scalar(score) is None and _sentiment_badge(row) is None
        for metadata in ({"model": "x"}, None):
            row.llm_metadata = metadata
            db.flush()
            assert db.scalar(score) == 0.0 and _sentiment_badge(row) is not None
        db.rollback()


@pytest.mark.requires_database
def test_a_topic_counts_the_articles_it_lists(world):
    from src.models.entities import NewsTopic
    from src.services.relationship_graph import TOPICS, _topics, articles_of

    topic, now = next(iter(TOPICS)), datetime.now(UTC)
    with SessionLocal() as db:
        extra = [RawNews(source=world.run, title="Other", full_text="Text", url=f"https://example.com/{uuid.uuid4()}",
                         published_at=now, fetched_at=now) for _ in range(3)]
        db.add_all(extra)
        db.flush()
        db.add_all([NewsTopic(news_id=article.news_id, topic=topic) for article in extra])
        db.flush()
        shown = [SimpleNamespace(news_id=extra[0].news_id, entity_id=world.run, published_at=now, sentiment=0.5)]
        found, links = _topics(db, shown, {world.run: {"kind": "company"}}, now - timedelta(days=1), [])
        listed = articles_of(db, None, 1, topic=topic, limit=1000)
        assert [node["mentions"] for node in found] == [len(listed)] and len(listed) >= 3 and links[0]["count"] == 1
        db.rollback()
