"""Calendar tab: events, filters and views."""
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from src.gui.tabs.calendar import data, views
from src.gui.tabs.calendar.callbacks import other_month
from src.gui.tabs.calendar.export import to_ics
from src.gui.tabs.calendar.kinds import KINDS
from src.services import event_calendar
from src.services.event_calendar import CalendarEvent
from src.utils.company_names import short_name

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)
TODAY = date(2027, 1, 2)
NAN = float("nan")


def _shown(component) -> str:
    return json.dumps(component.to_plotly_json(), default=lambda part: part.to_plotly_json())


@pytest.mark.parametrize(("link", "clickable"), [
    ("https://example.test/events", True),
    ("data:text/plain,synthetic", False),
])
def test_calendar_only_renders_web_links(link, clickable):
    row = views.event_row(CalendarEvent("news", TODAY, "Calendar fixture", link=link), iter(()))
    title = row.children[2].children[0].children

    if clickable:
        assert title.href == link
        assert title.rel == "noopener noreferrer"
    else:
        assert title == "Calendar fixture"


def test_dates_in_the_config_are_valid_and_inside_the_coverage():
    start, end = event_calendar.economic_coverage()
    events = event_calendar.economic_events(start, end)
    assert len(events) == sum(len(s["dates"]) for s in event_calendar._economic_calendar()["series"])
    assert {event.kind for event in events} <= set(KINDS)
    assert all(event.day.weekday() < 5 for event in events)
    decision = next(event for event in events if event.title == "Fed rate decision")
    assert decision.at.astimezone(UTC) == datetime(2027, 1, 27, 19, tzinfo=UTC)


def test_options_expire_a_day_earlier_on_a_holiday():
    assert event_calendar.expiry_day(2027, 1) == date(2027, 1, 15)
    assert event_calendar.expiry_day(2027, 6) == date(2027, 6, 17)  # Juneteenth is made up for on that Friday
    events = event_calendar.expiry_events(date(2026, 12, 1), date(2027, 3, 31))
    assert [event.title for event in events] == ["Triple witching", *["US options expire"] * 2, "Triple witching"]


def test_exchanges_share_a_holiday():
    event, = event_calendar.exchange_events(date(2027, 3, 26), date(2027, 3, 26))
    assert "Good Friday" in event.title and "New York" in event.detail and "London" in event.detail
    assert event.regions == {"us", "europe", "asia"}


@pytest.mark.parametrize(("symbol", "region"), [
    ("AAPL", "us"), ("BRK.B", "us"), ("SAP.DE", "europe"), ("7203.T", "asia"), ("SHOP.TO", "")])
def test_region_follows_the_exchange(symbol, region):
    assert event_calendar.region_of(symbol) == region


def test_reports_are_past_announced_or_without_figures():
    def report(at, estimate, reported):
        return data.report_event("A", "Acme", pd.Timestamp(at, tz="UTC"), estimate, reported, NOW)

    past = report("2026-11-02 12:00", 2.0, 2.5)
    assert past.title == "Acme reported" and past.detail == "EPS 2.50, expected 2.00 (+25.0%)"
    assert past.tone == "text-success"
    assert report("2026-11-02 12:00", NAN, 2.5).detail == "EPS 2.50"
    assert report("2027-02-02 12:00", 2.0, NAN).title == "Acme reports"
    assert "No figures yet" in report("2027-01-01 12:00", 2.0, NAN).detail


def test_earnings_count_companies_still_loading_and_join_double_entries(monkeypatch):
    frame = pd.DataFrame({"estimate": [1.0, 1.0], "reported": [1.1, NAN]},
                         index=pd.DatetimeIndex(["2027-01-04 12:00", "2027-01-04 13:00"], tz="UTC"))
    monkeypatch.setattr(data, "market_data", SimpleNamespace(
        known_earnings=lambda symbol: (frame, True) if symbol == "A" else (None, symbol == "FUND")))
    events, loading = data.earnings_events({"A": "Acme", "FUND": "Fund", "NEW": "New"},
                                           date(2027, 1, 1), date(2027, 1, 31), NOW)
    assert loading == 1
    assert [event.detail for event in events] == ["EPS 1.10, expected 1.00 (+10.0%)"]


def test_filters_work_together():
    fed = CalendarEvent("central_bank", TODAY, "Fed", regions=frozenset({"us"}))
    acme = CalendarEvent("earnings", TODAY, "Acme reports", companies=(("ACM.DE", "Acme"),), regions=frozenset({"europe"}))
    both = [acme, fed]
    assert data.filter_events(both) == [fed, acme]  # the more important kind first
    assert data.filter_events(both, symbols={"ACM.DE"}) == [acme]
    assert data.filter_events(both, symbols=set()) == []  # holdings only, but none
    assert data.filter_events(both, regions=["us"]) == [fed]
    assert data.filter_events(both, search="REPORTS acm") == [acme]
    assert data.filter_events(both, regions=["us"], search="acme") == []


def test_predictions_count_only_the_companies_asked_for():
    rows = [["2027-01-01", "A", "Acme", 2], ["2027-01-05", "A", "Acme", 1], ["2027-01-05", "B.DE", "Bolt", 3],
            ["2027-02-05", "A", "Acme", 9]]
    span = ([], date(2027, 1, 1), date(2027, 1, 31), NOW)
    ended, coming = data.prediction_events(rows, *span, None, [])
    assert ended.title == "2 predictions ended" and ended.detail == "No result yet"
    assert ended.at.astimezone(UTC).hour == 21 and coming.at > NOW
    assert coming.title == "4 predictions end" and coming.companies[0][0] == "B.DE"
    assert data.prediction_events(rows, *span, {"A"}, [])[1].title == "1 prediction ends"
    assert [e.title for e in data.prediction_events(rows, *span, None, ["europe"])] == ["3 predictions end"]


def test_ended_predictions_show_how_many_were_right():
    results = [["2026-12-30", "A", "Acme", 3, 3, 2], ["2026-12-30", "B.DE", "Bolt", 1, 1, 1]]
    span = (date(2026, 12, 28), date(2027, 1, 31), NOW)
    event, = data.prediction_events([["2026-12-30", "A", "Acme", 2]], results, *span, None, [])
    assert event.title == "6 predictions ended" and event.detail == "3 of 4 right (75%), 2 without a result"
    assert event.companies[0] == ("A", "Acme")


def test_holdings_are_marked_and_come_first():
    news = CalendarEvent("news", TODAY, "Both", companies=(("A", "Acme"), ("B", "Bolt")))
    other = CalendarEvent("news", TODAY, "Another", companies=(("A", "Acme"),))
    first, second = data.filter_events(data.mark_holdings([other, news], {"B"}))
    assert first.title == "Both" and first.held and first.companies[0][0] == "B" and not second.held
    assert "You hold this" in _shown(views.day_panel([first], TODAY, TODAY))


def test_next_event_of_each_kind(monkeypatch):
    def event(kind, days, title, **more):
        return CalendarEvent(kind, TODAY + timedelta(days=days), title, **more)

    events = [event("economy", 0, "Over", at=NOW), event("earnings", 2, "First"),
              event("earnings", 5, "Mine", held=True), event("economy", 9, "Next"), event("economy", 20, "Later")]
    monkeypatch.setattr(data, "load_events", lambda *_args: (events, 0))
    coming = data.next_events(NOW, data.Filters(list(KINDS)))
    assert [item.title for item in coming] == ["Mine", "Next"]
    shown = _shown(views.next_row(coming, TODAY))
    assert "in 5 days" in shown and "calendar-jump" in shown
    assert views.next_row([], TODAY) is None


def test_export_follows_the_standard():
    at = datetime(2027, 1, 27, 19, tzinfo=UTC)
    text = to_ics([CalendarEvent("central_bank", at.date(), "Fed; rates, now", "ä" * 90, at),
                   CalendarEvent("holiday", date(2027, 12, 31), "Closed")], NOW)
    lines = text.split("\r\n")
    assert "\n" not in text.replace("\r\n", "") and all(len(line.encode()) <= 75 for line in lines)
    assert "DTSTART:20270127T190000Z" in lines and "SUMMARY:Fed\\; rates\\, now" in lines
    assert "DTEND;VALUE=DATE:20280101" in lines and "ä" * 90 in text.replace("\r\n ", "")
    assert len({line for line in lines if line.startswith("UID:")}) == 2


def test_strategy_days_begin_and_end():
    events = data.strategy_events(date(2027, 3, 1), date(2027, 3, 31))
    days = {event.title: event.day for event in events}
    assert days["Triple witching week begins"] == date(2027, 3, 12)
    assert days["Triple witching week ends"] == date(2027, 3, 19)


def test_names_lose_only_their_legal_form():
    assert [short_name(name) for name in ("Apple Inc.", "SAP SE", "JPMorgan Chase & Co.", "Inc.")] == [
        "Apple", "SAP", "JPMorgan Chase", "Inc."]


def test_month_shows_full_weeks_and_all_events():
    assert views.grid_range(TODAY) == (date(2026, 12, 28), date(2027, 1, 31))
    assert views.month_range(date(2027, 12, 31)) == (date(2027, 12, 1), date(2027, 12, 31))
    events = [CalendarEvent("holiday", TODAY, f"Event {i}") for i in range(5)]
    grid = _shown(views.month_grid(events, TODAY, TODAY))
    assert grid.count('"calendar-cell"') == 35 and "+3 more" in grid and "Event 2" not in grid
    assert "Event 4" in _shown(views.day_panel(events, TODAY, TODAY))
    assert "No events" in _shown(views.day_panel(events, TODAY + timedelta(days=1), TODAY))


def test_chart_buttons_of_one_company_have_their_own_ids():
    report = CalendarEvent("earnings", TODAY, "Acme reports", companies=(("A", "Acme"),))
    shown = _shown(views.event_list([report, report], TODAY))
    assert "calendar-0" in shown and "calendar-1" in shown


def test_note_if_economic_dates_are_unknown():
    assert views.coverage_note(TODAY, ["economy"]) is None
    assert views.coverage_note(date(2028, 2, 1), ["economy"]) is not None
    assert views.coverage_note(date(2028, 2, 1), ["holiday"]) is None


def test_changing_the_month():
    assert other_month(date(2026, 12, 9), True, TODAY) == TODAY
    assert other_month(date(2027, 1, 31), True, TODAY) == date(2027, 2, 1)
    assert other_month(date(2027, 1, 31), False, TODAY) == date(2026, 12, 1)


@pytest.mark.requires_database
def test_news_of_a_day_are_the_most_important_ones():
    from sqlalchemy import delete

    from src.models.analysis import ImpactScore
    from src.models.database import SessionLocal, engine
    from src.models.entities import Entity, NewsEntityMapping
    from src.models.processed_news import ProcessedNews
    from src.models.raw_news import RawNews

    run = uuid.uuid4().hex[:6].upper()
    at = datetime(2020, 5, 5, 12, tzinfo=UTC)
    ids = [uuid.uuid4() for _ in range(7)]
    with SessionLocal() as db:
        try:
            db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
            db.add_all(RawNews(news_id=i, source="S", published_at=at, title=f"{run} {n}", full_text="x",
                               url=f"https://example.com/{i}") for n, i in enumerate(ids))
            db.flush()
            for n, i in enumerate(ids):
                db.add(ProcessedNews(news_id=i, event_type="m_and_a", sentiment={"overall": 0.5}))
                db.add(NewsEntityMapping(news_id=i, entity_id=run))
                db.add(ImpactScore(news_id=i, entity_id=run, impact_score=0.3 + n / 10))
            db.commit()
            rows = data._read_news(engine, "2020-05-05", "2020-05-05", [run])
            nothing = data._read_news(engine, "2020-05-05", "2020-05-05", [])
            events = data.news_events(date(2020, 5, 5), date(2020, 5, 5), {run}, private=True)
        finally:
            db.rollback()
            for model in (ImpactScore, NewsEntityMapping, ProcessedNews, RawNews):
                db.execute(delete(model).where(model.news_id.in_(ids)))
            db.execute(delete(Entity).where(Entity.entity_id == run))
            db.commit()
    assert sorted(row["title"] for row in rows) == [f"{run} {n}" for n in range(2, 7)]
    assert nothing == [] and len(events) == 5
    assert events[0].companies == ((run, run),) and events[0].detail == "M&A, S"


@pytest.mark.requires_database
def test_all_events_load_together(monkeypatch):
    monkeypatch.setattr(data.market_data, "known_earnings", lambda symbol: (None, True))
    start, end = views.grid_range(TODAY)
    for only_holdings in (False, True):
        events, loading = data.load_events(start, end, NOW, data.Filters(list(KINDS), only_holdings=only_holdings))
        assert loading == 0 and bool({"holiday", "economy"} & {e.kind for e in events}) is not only_holdings


@pytest.mark.requires_database
def test_results_are_read_by_the_day_they_ended():
    from sqlalchemy import delete

    from src.models.database import SessionLocal, engine
    from src.models.entities import Entity
    from src.models.predictions import Prediction, PredictionOutcome

    run = uuid.uuid4().hex[:6].upper()
    made = datetime(2020, 5, 5, 15, tzinfo=UTC)  # a Tuesday before the close
    with SessionLocal() as db:
        ids = []
        try:
            db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
            db.flush()
            for correct in (True, False, None):
                prediction = Prediction(
                    entity_id=run, timestamp=made, created_at=made, horizon="1d", model_version="t", confidence=0.6,
                    direction_probabilities={"up": 0.6, "flat": 0.2, "down": 0.2}, expected_return={"mean": 1})
                db.add(prediction)
                db.flush()
                ids.append(prediction.prediction_id)
                db.add(PredictionOutcome(prediction_id=prediction.prediction_id, horizon_correct=correct, evaluation_timestamp=made,
                                         horizon_resolved_at=made + timedelta(days=2)))
            db.commit()
            read = [[row for row in event_calendar.ended_predictions(engine, day, day) if row[1] == run]
                    for day in ("2020-05-05", "2020-05-06", "2020-05-07")]
        finally:
            db.rollback()
            db.execute(delete(PredictionOutcome).where(PredictionOutcome.prediction_id.in_(ids)))
            db.execute(delete(Prediction).where(Prediction.prediction_id.in_(ids)))
            db.execute(delete(Entity).where(Entity.entity_id == run))
            db.commit()
    assert read == [[], [["2020-05-06", run, run, 3, 2, 1]], []]
