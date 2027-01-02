"""Dated events for the calendar: central banks, economic data, exchanges, expiries, ending predictions.

Dates of central banks and statistical offices are in ``config/economic_calendar.json``.
They are announced once a year and sometimes moved, so the file names its sources.
"""
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import Date, case, cast, func, select
from sqlalchemy.orm import Session

from src.models.database import utc_now
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.services.entity_queries import priced_entity_ids
from src.services.horizon_outcomes import HORIZON_SESSIONS, SESSION_CLOSE
from src.services.market_hours import EXCHANGES, new_york_close, phases_of, special_days
from src.utils.cache import cached_query

_ECONOMIC_CALENDAR = Path(__file__).resolve().parents[2] / "config" / "economic_calendar.json"
_ENDING_TTL = 60

US, EUROPE, ASIA = "us", "europe", "asia"
_EXCHANGE_REGIONS = {"NYC": US, "LON": EUROPE, "FRA": EUROPE, "PAR": EUROPE, "ZRH": EUROPE,
                     "TYO": ASIA, "HKG": ASIA, "SHA": ASIA}

# Yahoo marks exchanges by a suffix; US symbols have none, or one letter for the share class
_EUROPEAN = frozenset("DE F L PA AS BR LS MI MC SW VI ST CO OL HE IR WA PR BE DU HM MU SG AT IS".split())
_ASIAN = frozenset("T HK SS SZ KS KQ TW TWO NS BO SI AX NZ JK KL BK".split())

# Older predictions without a result belong to securities without prices
_MAX_AGE = timedelta(days=60)

# Most predicted securities trade there; elsewhere a holiday can shift the end by a day
_NEW_YORK = next(exchange for exchange in EXCHANGES if exchange.code == "NYC")

_FRIDAY = 4
_QUARTER_ENDS = (3, 6, 9, 12)


@dataclass(frozen=True)
class CalendarEvent:
    kind: str
    day: date  # by the clock of the user if the event has a time
    title: str
    detail: str = ""
    at: datetime | None = None
    companies: tuple[tuple[str, str], ...] = ()  # (symbol, name)
    regions: frozenset[str] = frozenset()
    link: str = ""
    tone: str = ""  # CSS class of the detail
    sentiment: float | None = None
    held: bool = False  # concerns something the user holds; must not reach a log or Redis
    until: datetime | None = None
    strategy_id: str = ""
    routine: bool = False  # every day or week: views sum these up instead of naming each
    verdicts: tuple = ()  # what the predictions say about the companies, see calendar/recommendations.py


def region_of(symbol: str) -> str:
    """Region of the exchange a symbol trades at; empty for others, such as Toronto."""
    _, dot, suffix = symbol.rpartition(".")
    if not dot or suffix in ("A", "B"):
        return US
    return EUROPE if suffix in _EUROPEAN else ASIA if suffix in _ASIAN else ""


def regions_of(companies) -> frozenset[str]:
    return frozenset(region_of(symbol) for symbol, _ in companies) - {""}


@lru_cache(maxsize=1)
def _economic_calendar() -> dict:
    return json.loads(_ECONOMIC_CALENDAR.read_text(encoding="utf-8"))


def economic_coverage() -> tuple[date, date]:
    """First and last day for which the dates of central banks and economic data are known."""
    calendar = _economic_calendar()
    return date.fromisoformat(calendar["from"]), date.fromisoformat(calendar["until"])


def economic_events(start: date, end: date) -> list[CalendarEvent]:
    """Rate decisions and economic data from ``start`` to ``end``, both included."""
    events = []
    for series in _economic_calendar()["series"]:
        for text in series["dates"]:
            day, at = date.fromisoformat(text), None
            if series["time"]:
                at = datetime.combine(day, time.fromisoformat(series["time"]), ZoneInfo(series["timezone"]))
                day = at.astimezone().date()
            if start <= day <= end:
                events.append(CalendarEvent(series["kind"], day, series["title"], series["detail"], at,
                                            regions=frozenset({series["region"]}), link=series["source"]))
    return events


def market_event_times(start: datetime, end: datetime) -> dict[str, list[datetime]]:
    """Times of the events whose past dates are known as well (``past`` in the file), by their title.

    Before ``past_from`` nothing is known, so nothing may be concluded from a missing event there.
    """
    found = {}
    for series in _economic_calendar()["series"]:
        if "past" in series:
            clock, zone = time.fromisoformat(series["time"]), ZoneInfo(series["timezone"])
            times = (datetime.combine(date.fromisoformat(day), clock, zone) for day in (*series["past"], *series["dates"]))
            found[series["title"]] = sorted(at for at in times if start <= at <= end)
    return found


def past_known_from() -> datetime:
    return datetime.combine(date.fromisoformat(_economic_calendar()["past_from"]), time(), ZoneInfo(_NEW_YORK.timezone))


def exchange_events(start: date, end: date) -> list[CalendarEvent]:
    """Holidays and shortened days; exchanges with the same one share an event."""
    shared: dict[tuple[date, str], list] = {}
    for exchange in EXCHANGES:
        for entry in special_days(exchange, start, (end - start).days + 1):
            shared.setdefault(entry, []).append(exchange)
    return [CalendarEvent("holiday", day, text, ", ".join(exchange.city for exchange in exchanges),
                          regions=frozenset(_EXCHANGE_REGIONS[exchange.code] for exchange in exchanges))
            for (day, text), exchanges in shared.items()]


def trading_hours(start: date, end: date) -> list[CalendarEvent]:
    """Regular hours of the exchanges in the top bar, on every session."""
    events = []
    for exchange in filter(lambda exchange: exchange.pinned, EXCHANGES):
        zone = ZoneInfo(exchange.timezone)
        for offset in range(-1, (end - start).days + 2):
            day = start + timedelta(days=offset)
            hours = [clock for kind, *clock in phases_of(exchange, day) if kind == "open"]
            if not hours:
                continue
            opens, closes = (datetime.combine(day, time.fromisoformat(clock), zone) for clock in (hours[0][0], hours[-1][1]))
            if start <= opens.astimezone().date() <= end:
                early = exchange.early_close(day)
                events.append(CalendarEvent(
                    "day_trading", opens.astimezone().date(), f"{exchange.city} trades",
                    exchange.name + (", closes early" if early else ""), opens,
                    regions=frozenset({_EXCHANGE_REGIONS[exchange.code]}), until=closes, routine=True))
    return events


def _is_session(day: date) -> bool:
    return day.weekday() < 5 and day not in _NEW_YORK.holidays(day.year)


def expiry_day(year: int, month: int) -> date:
    """Third Friday of the month, or the session before if New York is closed."""
    first = date(year, month, 1)
    day = first + timedelta(days=(_FRIDAY - first.weekday()) % 7 + 14)
    while not _is_session(day):
        day -= timedelta(days=1)
    return day


def expiry_events(start: date, end: date) -> list[CalendarEvent]:
    """Days on which the monthly US options expire."""
    events, year, month = [], start.year, start.month
    while (year, month) <= (end.year, end.month):
        day, quarterly = expiry_day(year, month), month in _QUARTER_ENDS
        if start <= day <= end:
            events.append(CalendarEvent(
                "expiry", day, "Triple witching" if quarterly else "US options expire",
                "Stock options, index options and index futures expire; trading is often heavy" if quarterly
                else "Monthly options on stocks and indices", regions=frozenset({US})))
        year, month = year + month // 12, month % 12 + 1
    return events


@lru_cache(maxsize=4096)  # asked for every group of predictions, but there are few days
def last_session(entry: date, horizon: str) -> date:
    """Day whose close ends the horizon, as in ``horizon_outcomes.forward_return``.

    ``entry`` is the first day whose close comes after the prediction. If it is no
    session, the next one is the entry.
    """
    day, left = entry, HORIZON_SESSIONS[horizon]
    while not _is_session(day):
        day += timedelta(days=1)
    while left:
        day += timedelta(days=1)
        left -= _is_session(day)
    return day


def close_of(day: date) -> datetime:
    return new_york_close(day)


def horizon_end(created_at: datetime, horizon: str) -> datetime:
    """Close at which a prediction ends. Made after a close, it starts at the next one."""
    made = created_at.astimezone(ZoneInfo(_NEW_YORK.timezone))
    entry = made.date() + timedelta(days=made > close_of(made.date()))
    return close_of(last_session(entry, horizon))


def running_since(horizon: str, now: datetime) -> datetime:
    """Predictions made after this moment have not ended at ``now``."""
    entry = now.astimezone(ZoneInfo(_NEW_YORK.timezone)).date()
    while close_of(last_session(entry, horizon)) > now:
        entry -= timedelta(days=1)
    return close_of(entry)


def _entry_day(first: date, last: date):
    """First day whose close comes after the prediction, in SQL, for predictions made in the period."""
    made = func.timezone(_NEW_YORK.timezone, Prediction.created_at)
    usual = close_of(last).replace(hour=0) + SESSION_CLOSE
    early = defaultdict(list)
    for day in (first + timedelta(days=number) for number in range((last - first).days + 1)):
        if missing := usual.hour - close_of(day).hour:
            early[timedelta(hours=missing)].append(day)
    sooner = case(*((cast(made, Date).in_(days), missing) for missing, days in early.items()),
                  else_=timedelta(0)) if early else timedelta(0)
    # Shifted so that whatever came after the close belongs to the next day
    return cast(made + (timedelta(days=1) - SESSION_CLOSE) + sooner, Date).label("entry")


@cached_query(key_prefix="calendar:ended", ttl=_ENDING_TTL)
def ended_predictions(db_engine, start: str, end: str) -> list[list]:
    """[ISO day, symbol, name, number, judged, right] of the predictions with a final result that ended in the period."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    entry, correct = _entry_day(first - _MAX_AGE, last), PredictionOutcome.horizon_correct
    statement = (
        select(entry, Prediction.horizon, Prediction.entity_id, Entity.entity_name, func.count(), func.count(correct),
               func.count().filter(correct.is_(True)))
        .join(Entity, Entity.entity_id == Prediction.entity_id)
        .join(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(Prediction.created_at >= close_of(first - _MAX_AGE), Prediction.created_at <= close_of(last),
               Prediction.horizon.in_(list(HORIZON_SESSIONS)), PredictionOutcome.horizon_resolved_at.is_not(None))
        .group_by(entry, Prediction.horizon, Prediction.entity_id, Entity.entity_name)
    )
    found: dict[tuple, list[int]] = {}
    with Session(db_engine) as db:
        for day, horizon, symbol, name, *numbers in db.execute(statement):
            ended = last_session(day, horizon)
            if first <= ended <= last:
                key = (ended.isoformat(), symbol, name)
                found[key] = [a + b for a, b in zip(found.get(key, (0, 0, 0)), numbers, strict=True)]
    return [[*key, *found[key]] for key in sorted(found)]


@cached_query(key_prefix="calendar:ending", ttl=_ENDING_TTL)
def ending_predictions(db_engine) -> list[list]:
    """[ISO day, symbol, name, number] of the predictions without a final result, by the day they end."""
    today = utc_now().date()
    entry = _entry_day(today - _MAX_AGE, today)
    statement = (
        select(entry, Prediction.horizon, Prediction.entity_id, Entity.entity_name, func.count())
        .join(Entity, Entity.entity_id == Prediction.entity_id)
        .outerjoin(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(Prediction.created_at >= utc_now() - _MAX_AGE, Prediction.horizon.in_(list(HORIZON_SESSIONS)),
               PredictionOutcome.horizon_resolved_at.is_(None), Prediction.entity_id.in_(priced_entity_ids()))
        .group_by(entry, Prediction.horizon, Prediction.entity_id, Entity.entity_name)
    )
    ending = Counter()
    with Session(db_engine) as db:
        for day, horizon, symbol, name, count in db.execute(statement):
            ending[last_session(day, horizon).isoformat(), symbol, name] += count
    return [[*key, ending[key]] for key in sorted(ending)]
