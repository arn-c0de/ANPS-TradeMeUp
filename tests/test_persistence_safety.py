import base64
import json
import os

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from xgboost import XGBClassifier

from scripts.train_prediction_model import save_model
from src.agents.prediction_agent import PredictionAgent
from src.config.settings import settings
from src.gui.tabs.databases import history, transfer
from src.ml.feature_engineering import FeatureEngineer


def test_native_prediction_model_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "model_path", str(tmp_path))
    version = "fixture"
    (tmp_path / f"{version}.pkl").write_bytes(b"old model data")
    assert PredictionAgent(version).models["5d"] is None

    monkeypatch.setattr(FeatureEngineer, "get_feature_names", staticmethod(lambda: ["a", "b"]))
    features = np.arange(12, dtype=float).reshape(6, 2)
    labels = np.array([0, 0, 1, 1, 2, 2])
    model = XGBClassifier(n_estimators=2, n_jobs=1).fit(features, labels)
    assert save_model(model, f"{version}_5d") == tmp_path / f"{version}_5d.ubj"
    agent = PredictionAgent(version)
    assert agent.models["1d"] is None  # a 5-day model says nothing about one day
    restored = agent.models["5d"]
    np.testing.assert_allclose(restored.predict_proba(features), model.predict_proba(features))
    np.testing.assert_array_equal(restored.classes_, model.classes_)

    monkeypatch.setattr(FeatureEngineer, "get_feature_names", staticmethod(lambda: ["a", "b", "c"]))
    assert PredictionAgent(version).models["5d"] is None


def test_replacement_rolls_back_if_any_imported_row_fails(monkeypatch):
    class Base(DeclarativeBase):
        pass

    class Record(Base):
        __tablename__ = "records"
        id: Mapped[int] = mapped_column(primary_key=True)
        name: Mapped[str]

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db, db.begin():
        db.add(Record(id=1, name="existing"))

    monkeypatch.setattr(transfer, "_engine", engine)
    monkeypatch.setattr(transfer, "_TABLE_ORDER_EXPORT", ["records"])
    monkeypatch.setattr(transfer, "_MODEL_MAP", {"records": Record})
    monkeypatch.setattr(transfer, "_MODEL_COLUMNS", {"records": {"id", "name"}})
    monkeypatch.setattr(transfer, "_COLUMN_ATTRS", {"records": {"id": "id", "name": "name"}})
    backup = {
        "format": transfer.EXPORT_FORMAT,
        "format_version": transfer.EXPORT_FORMAT_VERSION,
        "data": {"records": [{"id": 2, "name": "replacement"}, {"id": 3, "name": None}]},
    }

    outcome = transfer._execute_import(backup, "replace")

    assert outcome["errors"]
    with Session(engine) as db:
        assert db.get(Record, 1).name == "existing"
        assert db.get(Record, 2) is None


def test_invalid_date_range_does_not_run_an_unfiltered_import():
    backup = {
        "format": transfer.EXPORT_FORMAT,
        "format_version": transfer.EXPORT_FORMAT_VERSION,
        "data": {"raw_news": [{"title": "test row"}]},
    }

    outcome = transfer._execute_import(backup, "merge", "custom", "invalid-date")

    assert outcome == {"results": {}, "errors": ["Invalid custom date range."]}


def test_import_rejects_malformed_base64():
    content = json.dumps({
        "format": transfer.EXPORT_FORMAT,
        "format_version": transfer.EXPORT_FORMAT_VERSION,
        "data": {},
    })
    encoded = base64.b64encode(content.encode()).decode()

    assert transfer._parse_import_file(encoded)[1] is None
    assert transfer._parse_import_file(f"!!{encoded}")[0] is None


def test_export_respects_import_size_limit(tmp_path, monkeypatch):
    class Base(DeclarativeBase):
        pass

    class Record(Base):
        __tablename__ = "records"
        id: Mapped[int] = mapped_column(primary_key=True)
        name: Mapped[str]

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db, db.begin():
        db.add(Record(id=1, name="ü" * 100))

    monkeypatch.setattr(transfer, "_engine", engine)
    monkeypatch.setattr(transfer, "_TABLE_ORDER_EXPORT", ["records"])
    monkeypatch.setattr(transfer, "_MODEL_MAP", {"records": Record})
    monkeypatch.setattr(history, "HISTORY_FILE", tmp_path / "history.json")
    monkeypatch.setattr(transfer, "MAX_IMPORT_BYTES", 400)

    with pytest.raises(ValueError, match="import size limit"):
        transfer._export_db(["records"])

    assert history._load_history() == []
    history.HISTORY_FILE.write_text(
        json.dumps([{"notes": "token=synthetic-history-value", "stats": {"records": 1}}]), encoding="utf-8"
    )
    monkeypatch.setattr(transfer, "MAX_IMPORT_BYTES", 1000)
    content, stats = transfer._export_db(["records"])
    backup, error = transfer._parse_import_file(base64.b64encode(content.encode()).decode())
    assert error is None
    assert stats == {"records": 1}
    assert backup["data"]["records"] == [{"id": 1, "name": "ü" * 100}]
    assert backup["import_history"] == [{"notes": "token=[REDACTED]", "stats": {"records": 1}}]
    assert "synthetic-history-value" not in history.HISTORY_FILE.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX links")
@pytest.mark.parametrize("method", ["symlink_to", "hardlink_to"])
def test_linked_files_are_not_read_as_export_history(tmp_path, monkeypatch, method):
    target, log = tmp_path / "fixture.json", tmp_path / "history.json"
    content = '[{"notes": "unrelated fixture content"}]'
    target.write_text(content, encoding="utf-8")
    getattr(log, method)(target)
    monkeypatch.setattr(history, "HISTORY_FILE", log)

    assert history._load_history() == []
    assert history._record_event("import", {}, notes="password=synthetic-note")
    assert json.loads(log.read_text(encoding="utf-8"))[0]["notes"] == "password=[REDACTED]"
    assert target.read_text(encoding="utf-8") == content


def test_import_metadata_is_redacted_before_truncation(monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "synthetic-configured-value")
    assert transfer._sanitise_str("Result: synthetic-configured-value", 12) == "Result: [RED"


def test_import_interprets_explicit_false_and_rejects_invalid_values():
    assert transfer._coerce_row({"visible": "false"}, "chart_overlays")["visible"] is False
    with pytest.raises(ValueError, match="chart_overlays.visible"):
        transfer._coerce_row({"visible": "unknown"}, "chart_overlays")
