"""Trading hours and holidays shown in the top bar."""
from datetime import UTC, date, datetime

import pytest

from src.services import market_indices
from src.services.market_hours import (
    EXCHANGES,
    _yearly_lists,
    easter_sunday,
    last_close,
    market_schedule,
    phases_of,
    upcoming_events,
)

BY_CODE = {exchange.code: exchange for exchange in EXCHANGES}


def _closing(code, day):
    return next((end for kind, _, end in reversed(phases_of(BY_CODE[code], day)) if kind == "open"), None)


def test_easter():
    assert [easter_sunday(year) for year in (2024, 2025, 2026, 2027)] == [
        date(2024, 3, 31), date(2025, 4, 20), date(2026, 4, 5), date(2027, 3, 28)]


@pytest.mark.parametrize("code, days", [
    # Holidays on weekdays as published by the exchanges
    ("NYC", ["2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
             "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25"]),
    ("LON", ["2026-01-01", "2026-04-03", "2026-04-06", "2026-05-04", "2026-05-25", "2026-08-31",
             "2026-12-25", "2026-12-28"]),
    ("FRA", ["2026-01-01", "2026-04-03", "2026-04-06", "2026-05-01", "2026-12-24", "2026-12-25",
             "2026-12-31"]),
    ("TYO", ["2026-01-01", "2026-01-02", "2026-01-12", "2026-02-11", "2026-02-23", "2026-03-20",
             "2026-04-29", "2026-05-04", "2026-05-05", "2026-05-06", "2026-07-20", "2026-08-11",
             "2026-09-21", "2026-09-22", "2026-09-23", "2026-10-12", "2026-11-03", "2026-11-23",
             "2026-12-31"]),
])
def test_holidays_of_2026(code, days):
    holidays = BY_CODE[code].holidays(2026)
    assert sorted(day.isoformat() for day in holidays if day.weekday() < 5) == days


def test_new_year_on_a_saturday_does_not_close_new_york_early():
    assert date(2021, 12, 31) not in BY_CODE["NYC"].holidays(2021)
    assert _closing("NYC", date(2021, 12, 31)) == "16:00"


def test_shortened_days():
    assert _closing("NYC", date(2026, 11, 27)) == "13:00"
    assert _closing("LON", date(2026, 12, 24)) == "12:30"
    assert _closing("FRA", date(2026, 12, 30)) == "14:00"
    assert _closing("FRA", date(2026, 12, 29)) == "17:30"


def test_weekend_is_closed_and_lunch_is_a_break():
    assert phases_of(BY_CODE["FRA"], date(2027, 1, 2)) == []
    assert phases_of(BY_CODE["TYO"], date(2027, 1, 5)) == [
        ("open", "09:00", "11:30"), ("break", "11:30", "12:30"), ("open", "12:30", "15:30")]


def test_schedule_follows_daylight_saving_time():
    def opening(now):
        new_york = market_schedule(now)[0]
        return next(datetime.fromtimestamp(start / 1000, UTC).hour
                    for kind, start, _ in new_york["phases"] if kind == "open")

    assert opening(datetime(2027, 1, 12, tzinfo=UTC)) == 14
    assert opening(datetime(2027, 7, 13, tzinfo=UTC)) == 13


def test_last_close():
    frankfurt = BY_CODE["FRA"]
    assert last_close(frankfurt, datetime(2027, 1, 5, 12, tzinfo=UTC)) is None
    # Over New Year back to the shortened last day of the year
    assert last_close(frankfurt, datetime(2027, 1, 2, 12, tzinfo=UTC)) == datetime(2026, 12, 30, 13, tzinfo=UTC)
    # Before the opening it is the day before, in the lunch break there is none
    assert last_close(frankfurt, datetime(2027, 1, 6, 7, tzinfo=UTC)) == datetime(2027, 1, 5, 16, 30, tzinfo=UTC)
    assert last_close(BY_CODE["TYO"], datetime(2027, 1, 5, 3, tzinfo=UTC)) is None


def test_upcoming_events_share_an_entry():
    events = upcoming_events(datetime(2026, 12, 20, tzinfo=UTC), limit=20)
    christmas = [e["cities"] for e in events if e["text"] == "Closed: Christmas Day"]
    assert christmas == ["New York, London, Frankfurt, Paris, Zurich, Hong Kong"]
    assert {"date": "2026-12-30", "text": "Closes early at 14:00", "cities": "Frankfurt"} in events


def test_a_final_index_quote_is_loaded_once(monkeypatch):
    calls = []

    def quote(symbol):
        calls.append(symbol)
        return {"price": 100.0, "change_percent": 1.5, "market_time": 1, "timestamp": datetime.now()}

    monkeypatch.setattr(market_indices, "_final", {})
    monkeypatch.setattr(market_indices.market_data, "get_live_price", quote)
    weekend = datetime(2026, 10, 3, 12, tzinfo=UTC)
    frankfurt = market_indices.index_quotes(weekend)["FRA"]
    assert (frankfurt["price"], frankfurt["change"], frankfurt["time"]) == (100.0, 1.5, 1)
    market_indices.index_quotes(weekend)
    assert len(calls) == len(EXCHANGES)
    market_indices.index_quotes(datetime(2026, 10, 6, 8, tzinfo=UTC))  # Frankfurt trades
    assert calls.count("^GDAXI") == 2


def test_lunar_holidays_come_from_the_lists_of_the_exchanges():
    hong_kong, shanghai = (next(e for e in EXCHANGES if e.code == code) for code in ("HKG", "SHA"))
    assert phases_of(hong_kong, date(2027, 2, 5)) == [("open", "09:30", "12:00")]
    assert phases_of(shanghai, date(2027, 2, 5)) == phases_of(hong_kong, date(2027, 2, 8)) == []
    assert phases_of(hong_kong, date(2027, 2, 10)) and not phases_of(shanghai, date(2027, 2, 12))
    closed = sorted(f"{day:%m-%d}" for day in hong_kong.holidays(2027) if day.weekday() < 5)
    assert closed == ["01-01", "02-08", "02-09", "03-26", "03-29", "04-05", "05-13", "06-09", "07-01", "09-16",
                      "10-01", "10-08", "12-27"]  # as in the circular of the exchange
    assert "until 2027" in hong_kong.note
    assert shanghai.holidays(2035)  # a year without a list keeps the holidays that follow rules
    for exchange in (hong_kong, shanghai):
        listed = _yearly_lists()[exchange.code]["years"]
        assert all(day[:4] == year and date.fromisoformat(day).weekday() < 5
                   for year, entry in listed.items() for day in (*entry["closed"], *entry.get("early", {})))
