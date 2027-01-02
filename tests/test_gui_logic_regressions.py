"""Regression tests for logic errors in the dashboard that need no database."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from src.gui.helpers.prediction_details import performance as popup
from src.gui.tabs.databases import transfer
from src.services.market_data import MarketDataProvider


def _performance(monkeypatch, made_at, days, closes):
    bars = pd.DataFrame(
        {"Close": closes, "High": closes, "Low": closes}, index=pd.DatetimeIndex(days, tz="UTC")
    )
    monkeypatch.setattr(MarketDataProvider, "get_historical_data", lambda *_, **__: bars)
    monkeypatch.setattr(MarketDataProvider, "get_live_price", lambda *_: None)
    pred = SimpleNamespace(
        timestamp=made_at,
        expected_return={"mean": 0.05, "is_percentage": False},
        direction_probabilities={"bullish": 0.8, "bearish": 0.1, "neutral": 0.1},
    )
    return popup._format_saved_performance(
        pred, SimpleNamespace(entity_id="AAPL"), SimpleNamespace(actual_return=9.0), True
    )


def test_weekend_prediction_does_not_claim_last_weeks_move(monkeypatch):
    saturday = datetime(2026, 1, 10, 12, tzinfo=UTC)
    result = _performance(
        monkeypatch, saturday, ["2026-01-05", "2026-01-08", "2026-01-09"], [80.0, 90.0, 100.0]
    )
    assert result["total_return_pct"] == 0


def test_weekend_prediction_includes_mondays_move(monkeypatch):
    saturday = datetime(2026, 1, 10, 12, tzinfo=UTC)
    result = _performance(monkeypatch, saturday, ["2026-01-09", "2026-01-12"], [100.0, 110.0])
    assert result["total_return_pct"] == pytest.approx(10)
    assert result["expected_return_pct"] == pytest.approx(5)


def test_custom_range_includes_its_last_day():
    start, end = transfer._cutoff_from_range("custom", "2026-01-31", "2026-01-31")
    assert start == datetime(2026, 1, 31).astimezone()
    assert start < datetime(2026, 1, 31, 23, 59).astimezone() < end


def test_import_keeps_long_texts():
    text = "x" * 25_000
    assert transfer._coerce_row({"full_text": text}, "raw_news")["full_text"] == text


def test_failed_export_raises(monkeypatch):
    def broken(_engine):
        raise RuntimeError("database gone")

    monkeypatch.setattr(transfer, "Session", broken)
    with pytest.raises(RuntimeError):
        transfer._export_db(["raw_news"])


def test_page_is_built_per_request():
    from src.gui.app import app

    # A static layout froze the default date ranges at server start
    assert callable(app.layout)


def test_manual_dates_replace_the_quick_filter():
    from datetime import timedelta

    from src.gui.tabs.statistics.utils import _filter_after_date_change

    today = datetime.now().date()
    yesterday, week_ago = str(today - timedelta(days=1)), str(today - timedelta(days=7))
    assert _filter_after_date_change(yesterday, str(today), "24h") == "24h"
    assert _filter_after_date_change(week_ago, str(today), "7d") == "7d"
    assert _filter_after_date_change(yesterday, str(today), "custom-24h") == "custom-24h"
    assert _filter_after_date_change(None, None, "all") == "all"
    assert _filter_after_date_change("2026-01-01", "2026-01-31", "24h") is None
    assert _filter_after_date_change("2026-01-01", "2026-01-31", "all") is None


@pytest.mark.requires_database
def test_simulation_views_handle_sells_and_missing_values():
    from sqlalchemy import delete

    from src.gui.tabs.dashboard.performers import get_top_performers
    from src.gui.tabs.simulations.table import get_simulation_table
    from src.models.database import SessionLocal, engine
    from src.models.entities import Entity
    from src.models.predictions import Prediction
    from src.models.trading_simulation import TradingSimulation

    run = uuid.uuid4().hex[:6]
    now = datetime.now(UTC)
    # (name, decision, expected return); large values keep them on top of other data
    trades = ((f"{run}buy", "buy", 800.0), (f"{run}sell", "sell", -900.0))
    names = [name for name, *_ in trades]
    with SessionLocal() as db:
        try:
            for name, decision, expected in trades:
                db.add(Entity(entity_id=name, entity_type="company", entity_name=name))
                db.flush()
                prediction = Prediction(
                    prediction_id=uuid.uuid4(), entity_id=name, timestamp=now, horizon="5d",
                    direction_probabilities={"up": 1.0}, expected_return={"mean": 0.01},
                    confidence=0.5, model_version=run, created_at=now - timedelta(days=6),
                )
                db.add(prediction)
                db.flush()
                # No cost, risk or position values
                db.add(TradingSimulation(
                    prediction_id=prediction.prediction_id, entity_id=name, horizon="5d",
                    decision=decision, expected_return_pct=expected, actual_return_pct=1.0,
                    created_at=now))
            db.commit()

            top = str(get_top_performers(engine))
            assert 0 < top.index(names[1]) < top.index(names[0])
            table = str(get_simulation_table(engine, entity_filter=names))
            assert all(name in table for name in names)
        finally:
            db.rollback()
            for model in (TradingSimulation, Prediction, Entity):
                db.execute(delete(model).where(model.entity_id.in_(names)))
            db.commit()


def test_small_amounts_keep_their_sign():
    from src.gui.utils.price_format import format_money

    assert format_money(-0.004, "USD") == "-$0.0040"
    assert format_money(0.004, "USD", signed=True) == "+$0.0040"
    assert format_money(-0.00001, "USD") == "$0.0000"


@pytest.mark.parametrize("value, expected", [
    (-0.004, ("0.00%", "text-muted")), (0.0, ("0.00%", "text-muted")), (None, ("N/A", "text-muted")),
    (1.204, ("+1.20%", "text-success")), (-0.006, ("-0.01%", "text-danger")),
])
def test_a_change_shown_as_zero_is_no_gain_and_no_loss(value, expected):
    from src.gui.utils.price_format import percent_change

    assert percent_change(value, missing="N/A") == expected


def test_statistics_date_bounds_are_local_days():
    from src.gui.tabs.statistics.utils import _parse_date_range

    start, end = _parse_date_range(("2026-01-31", "2026-01-31"))
    assert start == datetime(2026, 1, 31).astimezone()
    assert end.tzinfo and end.date() == start.date() and end > start
    assert _parse_date_range((datetime(2026, 1, 1, 8), None))[0] == datetime(2026, 1, 1, 8).astimezone()


def test_sentiment_bar_shows_shares_not_counts():
    from src.gui.tabs.statistics.entity_details import _sentiment_breakdown_column

    stats = {'positive': 6, 'neutral': 3, 'negative': 1, 'avg': 0.2, 'total': 10}
    bars = _sentiment_breakdown_column(stats).children[1].children[0].children
    assert [bar.value for bar in bars] == pytest.approx([60, 30, 10])


def test_entity_lists_leave_out_the_unsorted_remainder():
    from src.api.routers import entities as entity_api
    from src.gui.tabs.statistics import entities, metrics, sentiment
    from src.services import relationship_graph

    class Recorder:
        """Database session that only notes the statements."""

        def __init__(self):
            self.statements = []

        def execute(self, statement, *_):
            self.statements.append(statement)
            return self

        scalar = execute

        def all(self):
            return []

        def __iter__(self):
            return iter(())

    def leaves_it_out(query) -> bool:
        db = Recorder()
        query(db)
        return any("OTHER" in map(str, s.compile().params.values()) for s in db.statements)

    now = datetime.now(UTC)
    assert leaves_it_out(lambda db: sentiment._query_entity_sentiment_stats(db, None, None))
    assert leaves_it_out(lambda db: entities._query_entity_details(db, "", None, None, None, None))
    assert leaves_it_out(metrics._count_unique_mentioned_entities)
    assert leaves_it_out(lambda db: relationship_graph._load_mentions(db, now, []))
    assert leaves_it_out(lambda db: entity_api.get_entity_statistics(db=db))
