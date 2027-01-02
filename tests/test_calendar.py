"""Calendar tab: events, filters and views."""
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from src.gui.tabs.calendar import data, recommendations, reminders, views
from src.gui.tabs.calendar.callbacks import active_filters
from src.gui.tabs.calendar.export import to_ics
from src.gui.tabs.calendar.kinds import KINDS
from src.gui.tabs.calendar.recommendations import Outlook, Verdict
from src.services import event_calendar
from src.services.event_calendar import CalendarEvent
from src.services.event_hit_rate import CALM, REPORT, Score, count_around
from src.services.portfolio_advice import HitRate
from src.strategies import schedule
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
    assert len({(event.title, event.day) for event in events}) == len(events)
    times = {event.title: event.at and event.at.astimezone(UTC).hour for event in events if event.day == date(2027, 3, 18)}
    assert times == {"ECB rate decision": 13, "Bank of England rate decision": 12,
                     "Swiss National Bank rate decision": 8, "Bank of Japan rate decision": None}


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


def test_events_of_a_day_are_in_the_order_of_their_times():
    def event(title, hour=None, held=False):
        return CalendarEvent("news", TODAY, title, at=hour and NOW.replace(hour=hour), held=held)

    events = [event("Late", 18, held=True), event("Early", 7), event("Whole day")]  # as they come: holdings first
    for shown in (_shown(views.event_list(events, TODAY)), _shown(views.day_panel(events, TODAY, TODAY))):
        assert shown.index("Whole day") < shown.index("Early") < shown.index("Late")
    assert f'"data-day": "{TODAY}"' in _shown(views.event_list(events, TODAY))


def test_chart_buttons_of_one_company_have_their_own_ids():
    report = CalendarEvent("earnings", TODAY, "Acme reports", companies=(("A", "Acme"),))
    shown = _shown(views.event_list([report, report], TODAY))
    assert "calendar-0" in shown and "calendar-1" in shown


def test_note_if_economic_dates_are_unknown():
    assert views.coverage_note(TODAY, ["economy"]) is None
    assert views.coverage_note(date(2028, 2, 1), ["economy"]) is not None
    assert views.coverage_note(date(2028, 2, 1), ["holiday"]) is None


def test_callbacks_only_use_components_of_the_layout():
    import re

    from dash import Dash

    from src.gui.tabs.calendar import create_layout, register_callbacks

    app = Dash(__name__, suppress_callback_exceptions=True)
    register_callbacks(app)
    used = set(re.findall(r'"id": ?"(calendar-[a-z-]+)"', json.dumps(app._callback_list)))
    used |= {name for item in app._callback_list for name in re.findall(r"(calendar-[a-z-]+)\.", item["output"])}
    layout = _shown(create_layout())
    assert "calendar-reset" in used and not {name for name in used if f'"{name}"' not in layout and "digest" not in name}


def test_going_back_and_forward_follows_the_view():
    def go(view, day, forward):
        return views.step(view, day, forward, TODAY)

    assert go("month", date(2026, 12, 9), True) == TODAY
    assert go("month", date(2027, 1, 31), True) == date(2027, 2, 1)
    assert go("list", date(2027, 1, 31), False) == date(2026, 12, 1)
    assert go("day", date(2026, 12, 31), True) == date(2027, 1, 1)
    assert go("week", TODAY, True) == date(2027, 1, 4)
    assert go("week", date(2027, 1, 6), False) == TODAY
    assert go("year", TODAY, True) == date(2028, 1, 1) and go("year", date(2028, 5, 5), False) == TODAY


def test_zoom_finds_the_view_and_the_day_in_the_page():
    selected = date(2027, 3, 17)
    shown = _shown(views.calendar_view("year", [], selected, NOW, list(KINDS), [], Outlook()))
    assert '"data-view": "year"' in shown and '"data-day": "2027-03-17"' in shown
    months = [part.id["day"] for part in views.year_view([], selected, TODAY).children[0].children]
    # The selected day, today, or the first of the month
    assert len(months) == 12 and months[:4] == ["2027-01-02", "2027-02-01", "2027-03-17", "2027-04-01"]
    assert shown.count("cal-year-day selected") == 1


def test_title_names_the_period():
    assert "Week 53, 28 Dec to 3" in _shown(views.html.Div(views.period_title("week", TODAY)))
    assert "January" not in _shown(views.html.Div(views.period_title("year", TODAY)))


def _outlook(rate=0.6, **actions):
    return Outlook({symbol: Verdict(symbol, f"{symbol} Corp", action, {"buy": 0.5, "sell": -0.5}.get(action, 0), 2.0, 3)
                    for symbol, action in actions.items()}, HitRate(500, rate, 0.5))


def test_recommendations_are_only_directions_while_predictions_fail():
    report = CalendarEvent("earnings", TODAY, "Acme reports", companies=(("A", "Acme"),))
    for outlook, word in ((_outlook(A="buy"), "Predictions: buy"), (_outlook(0.4, A="buy"), "Predictions: may rise")):
        judged = outlook.judge(report, TODAY)
        assert word in _shown(views.event_row(judged, iter([0]), outlook))
        assert outlook.judge(report, TODAY + timedelta(days=1)).verdicts == ()  # over
    for rate, text, color in ((0.4, "What to do: nothing", False), (0.6, "Trade tab", True)):
        outlook = _outlook(rate, A="buy")
        event = outlook.judge(report, TODAY)
        box = views.outlook_part(outlook, TODAY, TODAY)
        panel = _shown(views.day_panel([event], TODAY, TODAY, outlook, box))
        assert panel.index(text) < panel.index("Acme reports") and ("cal-verdict buy" in panel) is color
        assert text in _shown(views.day_view([event], TODAY, TODAY, NOW, outlook, box))
    assert "What to do" not in _shown(views.day_panel([report], TODAY, TODAY))
    assert views.outlook_part(_outlook(A="buy"), TODAY + timedelta(days=60), TODAY) is None


def test_nothing_is_to_be_sold_before_any_prediction_was_judged():
    outlook = Outlook(_outlook(A="sell").verdicts, HitRate(0, None))
    shown = _shown(views.outlook_part(outlook, TODAY, TODAY))
    assert "May fall (1)" in shown and "Sell" not in shown
    assert "What to do: nothing" in _shown(views.what_to_do(outlook))
    event, = recommendations.prediction_signals(outlook, NOW, None, [])
    assert event.title == "1 company may fall"


def test_a_date_of_a_strategy_is_not_a_signal():
    assert "Not a signal" in _shown(views.event_row(CalendarEvent("strategy", TODAY, "Plan"), iter(())))
    assert "Not a signal" not in _shown(views.event_row(CalendarEvent("signal", TODAY, "Signal"), iter(())))


def test_one_article_is_not_enough_to_buy_something_new():
    assert recommendations._action(0.5, 1, held=False) == "wait" and recommendations._action(0.5, 1, held=True) == "buy"
    assert recommendations._action(-0.5, 1, held=False) == "sell"


def test_signals_of_strategies_are_compared_with_the_predictions():
    found = {"trade_on": "2027-01-04", "rows": {"rsi_2_pullback": {"buy": ["A", "B"], "short": ["C"]},
                                                "nr7_range_breakout": {"buy": [], "short": []}}}
    event, = recommendations.strategy_signals(_outlook(A="buy", C="buy"), found, {"A": "Acme Inc."})
    assert event.day == date(2027, 1, 4) and event.title == "RSI(2) Pullback: 3 signals"
    assert "Buy Acme, B; Sell short C" in event.detail and "agree for 1 of 2" in event.detail
    assert "Check first" in _shown(views.event_row(event, iter(())))
    buy, sell = recommendations.prediction_signals(_outlook(A="buy", C="sell"), NOW, None, [])
    assert buy.title == "Predictions: buy 1 company" and sell.companies == (("C", "C Corp"),)
    assert buy.at.astimezone(UTC) == datetime(2027, 1, 4, 14, 30, tzinfo=UTC)  # the next open
    assert recommendations.prediction_signals(_outlook(A="buy"), NOW, {"C"}, []) == []


def test_filters_by_strategy_and_recommendation():
    outlook = _outlook(A="buy", B="sell")
    events = [outlook.judge(CalendarEvent("earnings", TODAY, symbol, companies=((symbol, symbol),)), TODAY) for symbol in "AB"]
    events.append(CalendarEvent("strategy", TODAY, "S", strategy_id="sell_in_may"))
    assert [e.title for e in data.filter_events(events, actions=["sell"])] == ["B"]
    assert [e.title for e in data.filter_events(events, strategies=["sell_in_may"])] == ["S"]
    filters = data.Filters(["news"], strategies=["sell_in_may"], actions=["buy"])
    assert [component for component, _ in active_filters(filters)] == [
        "calendar-kinds", "calendar-strategies", "calendar-actions"]
    assert active_filters(data.Filters(list(KINDS))) == []


def test_day_trading_times_follow_the_session():
    normal = {slot.strategy_id: slot for slot in schedule.day_trades(date(2027, 1, 4), date(2027, 1, 4))}
    assert normal.keys() == schedule.INTRADAY.keys()
    assert normal["last_half_hour_momentum"].at.astimezone(UTC) == datetime(2027, 1, 4, 20, 30, tzinfo=UTC)
    short = {slot.strategy_id: slot for slot in schedule.day_trades(date(2027, 11, 26), date(2027, 11, 26))}
    assert "power_hour_breakout" not in short and short["red_to_green"].out_by.hour == 13
    assert schedule.day_trades(date(2027, 1, 18), date(2027, 1, 18)) == []  # holiday in New York
    hours = event_calendar.trading_hours(date(2027, 1, 18), date(2027, 1, 18))
    assert "Frankfurt trades" in {e.title for e in hours} and "New York trades" not in {e.title for e in hours}


def test_strategies_trade_on_their_days():
    def days(strategy, start=date(2027, 1, 1), end=date(2027, 12, 31)):
        return [slot.at.date() for slot in schedule.dated_trades(start, end) if slot.strategy_id == strategy]

    assert days("dogs_of_the_dow") == [date(2027, 1, 4)]
    assert days("january_small_cap_effect") == [date(2027, 1, 29), date(2027, 12, 31)]
    assert days("book_to_market_value") == [date(2027, 6, 30)]
    assert len(days("monthly_covered_call")) == 12 and len(days("sp500_equal_weight")) == 4
    assert days("pre_fomc_drift", end=date(2027, 1, 31)) == [date(2027, 1, 26), date(2027, 1, 27)]
    # A period does not change what is in it
    assert days("sector_momentum_rotation", date(2027, 2, 1), date(2027, 2, 1)) == [date(2027, 2, 1)]


@pytest.mark.parametrize(("hour", "drift"), [(12, date(2027, 2, 3)), (16, date(2027, 2, 4)), (22, date(2027, 2, 4))])
def test_strategies_around_a_report(hour, drift):
    at = datetime(2027, 2, 3, hour, tzinfo=UTC)
    slots = schedule.trades_around_reports([("A", "Acme", at), ("B", "Bolt", at)], date(2027, 1, 1), date(2027, 3, 31))
    days = {slot.title: slot.at.date() for slot in slots}
    assert days["Pre-earnings run-up: exit day"] == date(2027, 2, 2)
    assert days["Post-earnings announcement drift: entry day"] == drift
    assert days["Long Straddle Through Earnings: exit day"] == (date(2027, 2, 5) if hour == 22 else date(2027, 2, 4))
    assert all(len(slot.companies) == 2 for slot in slots)
    assert ("Anchored VWAP Confluence Reclaim" in days) is (hour != 16)


def test_every_strategy_has_a_date_or_signals_or_is_named_as_without():
    from src.strategies.catalog import load_strategies
    from src.strategies.rules import RULES

    assert schedule.dated() <= load_strategies().keys()
    assert schedule.dated() | RULES.keys() | set(schedule.undated()) == load_strategies().keys()


def test_daily_times_share_a_line_and_stay_out_of_the_year_and_the_export():
    events = [CalendarEvent("day_trading", TODAY, f"Daily {i}", at=NOW, until=NOW + timedelta(hours=2), routine=True)
              for i in range(5)] + [CalendarEvent("expiry", TODAY, "Expiry")]
    grid = _shown(views.month_grid(events, TODAY, TODAY))
    assert "5 daily times" in grid and "Expiry" in grid and "Daily 1" not in grid and "more" not in grid
    assert "5 daily times" in _shown(views.week_view(events, TODAY, TODAY))
    assert "Daily" not in _shown(views.year_view(events, TODAY, TODAY)) and "Daily" not in to_ics(events, NOW)
    shown = _shown(views.day_view(events, TODAY, TODAY, NOW, Outlook(), None))
    assert "Daily 4" in shown and "cal-now" in shown and "Expiry" in shown


def test_many_strategies_do_not_hide_other_events():
    planned = [CalendarEvent("strategy", TODAY, f"Plan {i}", at=NOW) for i in range(5)]
    events = [*planned, CalendarEvent("prediction", TODAY, "Ending", at=NOW)]
    for shown in (views.month_grid(events, TODAY, TODAY), views.week_view(events, TODAY, TODAY)):
        text = _shown(shown)
        assert "5 strategies" in text and "Ending" in text
    panel = _shown(views.day_panel(events, TODAY, TODAY))
    assert panel.index("Ending") < panel.index("5 strategies") < panel.index("Plan 4")
    assert "strategies" not in _shown(views.week_view(planned[:3], TODAY, TODAY))


def test_companies_are_named_once():
    event = CalendarEvent("signal", TODAY, "S", companies=(("A", "Acme"), ("B", "Bolt")))
    for actions, logos in (({"A": "buy", "B": "sell"}, False), ({"A": "buy", "B": "wait"}, True)):
        outlook = _outlook(**actions)
        assert ("logo-row" in _shown(views.event_row(outlook.judge(event, TODAY), iter(()), outlook))) is logos


def test_dashboard_names_the_next_decisions():
    from src.gui.tabs.dashboard_calendar import calendar_card, coming_economy

    coming = coming_economy(datetime(2027, 1, 8, 14, tzinfo=UTC))  # the jobs report is out since half an hour
    assert [event.title for event in coming] == [
        "US inflation (CPI)", "US retail sales", "Bank of Japan rate decision", "Fed rate decision"]
    assert "No fixed time" in _shown(calendar_card([], [], NOW, coming))


def test_times_of_a_day_name_the_companies():
    event = CalendarEvent("strategy", TODAY, "Reclaim", at=NOW, until=NOW + timedelta(hours=2), routine=True,
                          companies=(("A", "Acme Inc."),), strategy_id="anchored_vwap_confluence_reclaim")
    outlook = _outlook(A="sell")
    shown = _shown(views.day_view([outlook.judge(event, TODAY)], TODAY, TODAY, NOW, outlook, None))
    assert "Reclaim: Acme" in shown and "A Corp: sell" in shown


def test_keys_of_the_views_differ():
    assert sorted(label[0].lower() for _, label in views.VIEWS.values()) == ["d", "l", "m", "w", "y"]


def test_predictions_are_counted_for_the_events_in_their_horizon():
    def row(entity, day, hour, horizon, correct, rising=True):
        return SimpleNamespace(entity_id=entity, created_at=datetime(2026, 12, day, hour, tzinfo=UTC), horizon=horizon,
                               correct=correct, rising=rising)

    fed = [datetime(2026, 12, 9, 19, tzinfo=UTC)]
    reports = {"A": [datetime(2026, 12, 10, 21, 30, tzinfo=UTC)], "B": []}
    scores = count_around([
        row("A", 9, 15, "1d", True),  # ends on the 10th at 21:00: the decision, but not yet the report
        row("A", 9, 20, "5d", False),  # after the decision, before the report
        row("B", 8, 15, "5d", True, False),
        row("B", 10, 15, "1d", False),  # nothing
        row("C", 10, 15, "1d", True),  # its reports are unknown, so it is not without any
    ], {"Fed": fed}, reports)
    assert scores == {"Fed": Score(2, 2, 1, 1), REPORT: Score(1, 0, 1, 1), CALM: Score(1, 0, 1, 0)}


def test_past_dates_are_known_for_the_evaluation():
    times = event_calendar.market_event_times(datetime(2026, 7, 1, tzinfo=UTC), datetime(2027, 1, 31, tzinfo=UTC))
    assert {title: len(days) for title, days in times.items()} == {
        "Fed rate decision": 5, "US inflation (CPI)": 7, "US jobs report": 7}
    assert all(at.weekday() < 5 for days in times.values() for at in days)


def test_hit_rates_around_events_need_enough_cases():
    event = CalendarEvent("central_bank", TODAY, "Fed rate decision")

    def shown(*numbers):
        return _shown(views.html.Div(views.score_note(event, Outlook(around={"Fed rate decision": Score(*numbers)}))))

    assert "58% right" in shown(200, 116, 90, 4) and "text-success" in shown(200, 116, 90, 4)
    assert "text-danger" in shown(200, 116, 130, 4)  # buying everything was better
    assert "right" not in shown(200, 116, 90, 1) and "right" not in shown(50, 40, 20, 4)
    table = _shown(views.scores_part(Outlook(around={CALM: Score(200, 116, 90), REPORT: Score(9, 9, 9, 9)})))
    assert table.index("too few to judge") < table.index("58%")


@pytest.mark.requires_database
def test_hit_rates_are_read_from_the_database():
    from sqlalchemy import delete

    from src.models.database import SessionLocal, engine
    from src.models.entities import Entity
    from src.models.predictions import Prediction, PredictionOutcome
    from src.services.event_hit_rate import event_scores

    run, made = uuid.uuid4().hex[:6].upper(), datetime.now(UTC) - timedelta(days=20)
    before = event_scores(engine, {run: [made + timedelta(hours=1)]}).get(REPORT, Score(0, 0, 0))
    ids = [uuid.uuid4() for _ in range(3)]
    with SessionLocal() as db:
        try:
            db.add(Entity(entity_id=run, entity_type="company", entity_name=run))
            db.flush()
            for number, up in zip(ids, (0.6, 0.6, 0.2), strict=True):  # the last one says "flat"
                db.add(Prediction(prediction_id=number, entity_id=run, timestamp=made, created_at=made, horizon="5d",
                                  model_version="t", confidence=0.6, expected_return={"mean": 1},
                                  direction_probabilities={"up": up, "flat": 0.9 - up, "down": 0.1}))
                db.flush()
                db.add(PredictionOutcome(prediction_id=number, horizon_correct=number == ids[0], horizon_return=1.0,
                                         evaluation_timestamp=made, horizon_resolved_at=made))
            db.commit()
            after = event_scores(engine, {run: [made + timedelta(hours=1, minutes=1)]})[REPORT]
        finally:
            db.rollback()
            db.execute(delete(PredictionOutcome).where(PredictionOutcome.prediction_id.in_(ids)))
            db.execute(delete(Prediction).where(Prediction.prediction_id.in_(ids)))
            db.execute(delete(Entity).where(Entity.entity_id == run))
            db.commit()
    assert (after.count - before.count, after.right - before.right, after.events) == (2, 1, 1)


def test_reminders_name_what_has_a_time_in_the_next_day(monkeypatch):
    frame = pd.DataFrame({"estimate": [1.0], "reported": [NAN]}, index=pd.DatetimeIndex(["2027-01-27 21:30"], tz="UTC"))
    monkeypatch.setattr(data, "market_data", SimpleNamespace(known_earnings=lambda symbol: (frame, True)))
    held = [SimpleNamespace(ticker="A", name="Acme Inc.", has_reports=True),
            SimpleNamespace(ticker="F", name="Fund", has_reports=False)]
    found = reminders.coming_reminders(datetime(2027, 1, 27, 12, tzinfo=UTC), held)
    assert [item["title"] for item in found] == ["Fed rate decision", "Acme reports", "US GDP and PCE inflation"]
    assert found[0]["at"] == datetime(2027, 1, 27, 19, tzinfo=UTC).timestamp() * 1000
    # Over, and the one without a time on the 22nd
    assert reminders.coming_reminders(datetime(2027, 1, 21, 20, tzinfo=UTC), []) == []


def test_missing_strategies_are_explained():
    kinds = list(KINDS)
    assert views.hidden_strategies(["gap_and_go", "dogs_of_the_dow"], kinds) is None
    assert "Day trading times" in _shown(views.hidden_strategies(["gap_and_go"], ["strategy"]))
    assert "Check signals" in _shown(views.hidden_strategies(["rsi_2_pullback"], kinds))


@pytest.mark.requires_database
def test_holdings_are_read_once_for_a_page(monkeypatch):
    monkeypatch.setattr(data, "held_securities", lambda: pytest.fail("read again"))
    monkeypatch.setattr(data.market_data, "known_earnings", lambda symbol: (None, True))
    filters = data.Filters(list(KINDS))
    data.load_events(TODAY, TODAY, NOW, filters, Outlook(), [])
    data.next_events(NOW, filters, Outlook(), [])


def test_every_view_can_be_shown():
    for view in views.VIEWS:
        shown = views.calendar_view(view, [], TODAY, NOW, list(KINDS), [], _outlook(A="buy"))
        assert _shown(shown)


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
