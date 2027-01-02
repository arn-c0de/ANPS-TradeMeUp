"""Regression tests: short days in New York, and the days on which strategies trade."""
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import literal, select

from src.gui.tabs.calendar import data
from src.services import event_calendar
from src.services.event_calendar import CalendarEvent, horizon_end, running_since
from src.services.horizon_outcomes import forward_return, normalize_daily_bars
from src.strategies import outlook, schedule
from src.strategies.rules import RULES

NEW_YORK = ZoneInfo("America/New_York")


def _new_york(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=NEW_YORK)


@pytest.mark.parametrize("zone, made, entry", [
    ("America/New_York", "2026-11-27 12:59", "2026-11-27"), ("America/New_York", "2026-11-27 14:00", "2026-11-30"),
    ("America/New_York", "2026-11-30 14:00", "2026-11-30"), ("America/New_York", "2026-11-30 16:01", "2026-12-01"),
    ("Europe/Berlin", "2026-11-27 09:30", "2026-11-27"), ("Asia/Tokyo", "2026-11-26 23:00", "2026-11-27")])
def test_no_entry_at_a_close_that_is_over(zone, made, entry):
    days = pd.DatetimeIndex(["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"], tz=zone)
    bars = normalize_daily_bars(pd.DataFrame({"Close": range(100, 106)}, index=days))
    assert forward_return(bars, _new_york(made), 1, datetime(2027, 1, 1, tzinfo=UTC)).entry_day == date.fromisoformat(entry)


@pytest.mark.requires_database
@pytest.mark.parametrize("made", ["2026-11-27 12:00", "2026-11-27 14:00", "2026-11-27 17:00", "2026-11-30 14:00",
                                  "2026-12-24 15:00", "2026-07-02 14:00"])
def test_the_calendar_agrees_with_the_end_of_a_prediction(made, monkeypatch):
    from types import SimpleNamespace

    from src.models.database import SessionLocal

    made = _new_york(made)
    ends = horizon_end(made, "1d")
    assert running_since("1d", ends - timedelta(minutes=1)) < made <= running_since("1d", ends)
    monkeypatch.setattr(event_calendar, "Prediction", SimpleNamespace(created_at=literal(made)))
    with SessionLocal() as db:
        entry = db.scalar(select(event_calendar._entry_day(date(2026, 6, 1), date(2026, 12, 31))))
    assert event_calendar.last_session(entry, "1d") == ends.date()


def test_trades_at_the_close_of_a_short_day():
    slots = schedule.dated_trades(date(2026, 11, 27), date(2026, 11, 27))
    assert {f"{slot.at:%H:%M}" for slot in slots if slot.strategy_id in ("overnight_effect", "turn_of_the_month")} == {"13:00"}
    hours = {slot.strategy_id for slot in schedule.day_trades(date(2026, 11, 27), date(2026, 11, 27))}
    assert "power_hour_breakout" not in hours and "opening_gap_fade" in hours


def test_monthly_rankings_trade_at_the_first_open_of_the_month():
    days = outlook.sessions(date(2024, 1, 1), date(2026, 12, 31))
    steps = np.random.default_rng(1).normal(0, 0.01, (len(days), 12)).cumsum(axis=0)
    stocks = {f"S{i}": pd.DataFrame(dict.fromkeys(("Open", "High", "Low", "Close"), 100 * np.exp(steps[:, i])) | {"Volume": 1e6},
                                    index=days) for i in range(12)}
    monthly = ["cross_sectional_momentum_12_1", "time_series_momentum_12_month", "low_volatility_portfolio", "betting_against_beta"]
    for last, trades in ((date(2026, 11, 30), True), (date(2026, 12, 1), False)):
        rows = outlook.current_signals(stocks, last, monthly)["rows"]
        assert all(bool(row["buy"] or row["short"]) is trades for row in rows.values()), last


def test_no_weekend_trade_before_a_closed_monday():
    days = outlook.sessions(date(2027, 1, 1), date(2027, 2, 26))
    fridays = {day.date() for day, signal in RULES["monday_weekend_effect"].signal(pd.DataFrame(index=days)).items() if signal}
    assert date(2027, 1, 8) in fridays and not {date(2027, 1, 15), date(2027, 2, 12)} & fridays
    shown = {slot.at.date() for slot in schedule.dated_trades(date(2027, 1, 1), date(2027, 2, 26))
             if slot.strategy_id == "monday_weekend_effect"}
    assert shown == fridays


def test_windows_have_the_days_that_the_strategy_names():
    found = {(w.strategy_id, w.buy, w.sell) for w in outlook.windows(date(2027, 1, 1), date(2028, 6, 30))}
    assert ("options_expiration_week", date(2027, 2, 12), date(2027, 2, 19)) in found  # Monday is a holiday
    assert ("triple_witching", date(2027, 6, 11), date(2027, 6, 17)) in found  # Friday is one
    assert {sell for name, _, sell in found if name == "sell_in_may"} == {date(2027, 4, 30), date(2028, 4, 28)}


def test_report_strategies_only_know_the_hours_of_new_york():
    def report(symbol):
        at = datetime(2027, 2, 4, 21, 5, tzinfo=UTC)
        return CalendarEvent("earnings", at.date(), symbol, at=at, companies=((symbol, symbol),))

    shown = data.report_strategy_events([report("AAPL"), report("7203.T"), report("SAP.DE")], date(2027, 1, 1), date(2027, 3, 1))
    assert {symbol for event in shown for symbol, _ in event.companies} == {"AAPL"}
