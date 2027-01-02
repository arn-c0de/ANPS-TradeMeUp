"""Stored times are shown in the time zone of the system."""
import time
from datetime import UTC, date, datetime, timedelta

import pytest

from src.gui.tabs.databases.transfer import _cutoff_from_range
from src.gui.tabs.settings.deletion import _parse_day
from src.gui.tabs.statistics.utils import _parse_date_range
from src.gui.utils.time_format import day_end, day_start, local_time, sum_by_local_time


@pytest.fixture(autouse=True)
def berlin(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("stored, shown", [
    (datetime(2027, 1, 2, 1, 0, tzinfo=UTC), "2027-01-02 02:00"),
    (datetime(2027, 7, 1, 23, 30, tzinfo=UTC), "2027-07-02 01:30"),  # summer time, next day
    (datetime(2027, 1, 2, 1, 0), "2027-01-02 02:00"),  # without a zone it is UTC
])
def test_local_time(stored, shown):
    assert local_time(stored).strftime("%Y-%m-%d %H:%M") == shown


def test_date_filter_covers_the_local_day():
    assert day_start(date(2027, 1, 2)) == datetime(2027, 1, 1, 23, 0, tzinfo=UTC)
    assert day_end(date(2027, 1, 2)) == datetime(2027, 1, 2, 22, 59, 59, 999999, tzinfo=UTC)


def test_hours_add_up_to_local_days():
    rows = [(datetime(2027, 1, 1, 23, tzinfo=UTC), 2, 3), (datetime(2027, 1, 2, 22, tzinfo=UTC), 1, 1),
            (datetime(2027, 1, 1, 22, tzinfo=UTC), 4, 5)]
    assert sum_by_local_time(rows) == [(date(2027, 1, 1), 4, 5), (date(2027, 1, 2), 3, 4)]
    assert sum_by_local_time(rows[:1], hourly=True) == [(datetime(2027, 1, 2, 0), 2, 3)]


def test_picked_days_are_local_everywhere():
    start, end = datetime(2027, 1, 1, 23, tzinfo=UTC), datetime(2027, 1, 2, 23, tzinfo=UTC)
    last = end - timedelta(microseconds=1)
    assert _parse_date_range(("2027-01-02", "2027-01-02")) == (start, last)
    assert _cutoff_from_range("custom", "2027-01-02", "2027-01-02") == (start, last)
    assert (_parse_day("2027-01-02"), _parse_day("2027-01-02", end_of_day=True)) == (start, end)
