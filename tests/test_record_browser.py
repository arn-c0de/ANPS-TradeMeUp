"""Databases tab: paging through the records, and the limit of the log files."""
import uuid
from datetime import UTC, datetime
from os import name as os_name
from stat import S_IMODE

import dash
import pytest
from sqlalchemy import delete

from src.gui.helpers.record_browser import register_record_browser
from src.gui.tabs.databases import records
from src.models.database import SessionLocal
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.utils import activity_logger as activity


@pytest.mark.requires_database
def test_every_prediction_of_a_batch_is_on_one_page():
    run = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {uuid.uuid4() for _ in range(600)}
    with SessionLocal() as db:
        db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
        db.flush()
        db.add_all([Prediction(
            prediction_id=i, entity_id=run, timestamp=now, created_at=now, horizon="1d",
            direction_probabilities={"up": 1.0}, expected_return={}, confidence=0.5, model_version=run,
        ) for i in ids])
        db.commit()
    try:
        total = records._get_predictions_page(0)[1]
        shown = [row["prediction_id"] for page in range(-(-total // records.PAGE_SIZE))
                 for row in records._get_predictions_page(page)[0] if row["entity_id"] == run]
        assert len(shown) == len(ids)
        assert set(shown) == {str(i) for i in ids}
    finally:
        with SessionLocal() as db:
            db.execute(delete(Prediction).where(Prediction.entity_id == run))
            db.execute(delete(Entity).where(Entity.entity_id == run))
            db.commit()


def test_an_unreadable_table_is_not_shown_as_empty():
    def unreachable(_page):
        raise ConnectionError("secret-host")

    app = dash.Dash(__name__)
    register_record_browser(
        app, "pred", fetch_page=unreachable, page_size=20, headers=["ID"], row_cells=lambda _: [],
        id_field="id", empty_text="No predictions found.", delete_body=str)
    render = next(c["callback"].__wrapped__ for key, c in app.callback_map.items()
                  if "db-pred-table-container" in key)
    table, controls = render(0, None, None, None, "databases")
    assert "cannot be read" in str(table) and "secret-host" not in str(table)
    assert controls is None


def test_log_files_stay_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(activity, "MAX_LOG_BYTES", 500, raising=False)
    monkeypatch.setattr(activity.ActivityLogger, "_write_to_db", lambda *_: None)
    logger = activity.ActivityLogger(str(tmp_path))
    for number in range(100):
        logger.log_activity(f"line {number}")
    sizes = {path.name: path.stat().st_size for path in tmp_path.iterdir()}
    assert set(sizes) == {"pipeline_activity.log", "pipeline_activity.log.1", "dashboard.log", "dashboard.log.1"}
    assert max(sizes.values()) < 600
    kept = (tmp_path / "dashboard.log.1").read_text() + (tmp_path / "dashboard.log").read_text()
    assert "line 99" in kept and "line 90" in kept


@pytest.mark.skipif(os_name != "posix", reason="requires POSIX file permissions and links")
def test_log_rotation_restricts_old_file_and_keeps_link_target_intact(tmp_path, monkeypatch):
    monkeypatch.setattr(activity, "MAX_LOG_BYTES", 1)
    monkeypatch.setattr(activity.ActivityLogger, "_write_to_db", lambda *_: None)
    logger = activity.ActivityLogger(str(tmp_path))
    logger.dashboard_log.write_text("historical synthetic diagnostic", encoding="utf-8")
    logger.dashboard_log.chmod(0o644)
    target = tmp_path / "other.txt"
    target.write_text("independent file", encoding="utf-8")
    logger.activity_log.hardlink_to(target)

    logger.log_activity("next message")

    archive = tmp_path / "dashboard.log.1"
    assert S_IMODE(archive.stat().st_mode) == 0o600
    assert archive.read_text(encoding="utf-8") == "historical synthetic diagnostic"
    assert "next message" in logger.dashboard_log.read_text(encoding="utf-8")
    assert not (tmp_path / "pipeline_activity.log.1").exists()
    assert logger.activity_log.samefile(target)
    assert target.read_text(encoding="utf-8") == "independent file"
