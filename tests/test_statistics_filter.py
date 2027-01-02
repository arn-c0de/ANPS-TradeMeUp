"""Time filter of the Statistics tab."""
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete

from src.gui.tabs.statistics import create_layout, metrics
from src.models.database import SessionLocal, engine, utc_now
from src.models.entities import Entity
from src.models.predictions import Prediction


def test_the_layout_has_the_filter_controls():
    layout = str(create_layout())
    for control in ("stats-granularity", "stats-date-range", "quick-24h", "stats-reset-filter"):
        assert control in layout


@pytest.mark.requires_database
def test_the_figures_count_only_the_chosen_days():
    now = utc_now()
    ranges = [None, *(((now - timedelta(days=days)).date(), now.date()) for days in (30, 7))]

    def count():
        return [metrics._cached_totals(engine, *metrics._cache_window(*metrics._parse_date_range(r)))["totals"]
                for r in ranges]

    run = uuid.uuid4().hex[:8]
    before = count()
    with SessionLocal() as db:
        db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
        db.flush()
        db.add_all(Prediction(
            entity_id=run, timestamp=now - age, created_at=now - age, horizon="1d", model_version="test",
            direction_probabilities={"up": 1.0}, expected_return={"mean": 1.0}, confidence=0.5,
        ) for age in (timedelta(days=90), timedelta(days=20), timedelta(0)))
        db.commit()
    try:
        after = count()
        shown = [str(metrics.get_statistics_metrics(engine, date_range=r)) for r in ranges]
    finally:
        with SessionLocal() as db:
            for model in (Prediction, Entity):
                db.execute(delete(model).where(model.entity_id == run))
            db.commit()
    assert [new["predictions"] - old["predictions"] for old, new in zip(before, after, strict=True)] == [3, 2, 1]
    assert not any("Unable to load" in text for text in shown)
