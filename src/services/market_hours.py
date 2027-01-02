"""Trading hours and holidays of the most important stock exchanges.

Holidays follow from rules. Only those by the lunar calendar, and the days China adds
to its holidays, are a yearly list: ``config/exchange_holidays.json``. In a year without
one, the browser notices them by an index that does not move.
"""
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

DAYS_AHEAD = 14
EVENT_DAYS_AHEAD = 60
MONDAY, THURSDAY, SATURDAY, SUNDAY = 0, 3, 5, 6
_YEARLY_LISTS = Path(__file__).resolve().parents[2] / "config" / "exchange_holidays.json"

Holidays = dict[date, str]
Hours = tuple[tuple[str, str], ...]


@lru_cache(maxsize=1)
def _yearly_lists() -> dict:
    return json.loads(_YEARLY_LISTS.read_text(encoding="utf-8"))["exchanges"]


def _listed(code: str, year: int) -> Holidays:
    """Closed days of an exchange that follow no rule; empty for a year without a list."""
    closed = _yearly_lists()[code]["years"].get(str(year), {}).get("closed", {})
    return {date.fromisoformat(day): name for day, name in closed.items()}


def _lunar_note(code: str) -> str:
    return f"Lunar holidays such as New Year are only known until {max(_yearly_lists()[code]['years'])}"


def easter_sunday(year: int) -> date:
    """Gregorian Easter (Meeus/Jones/Butcher)."""
    a, b, c = year % 19, year // 100, year % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    month, day = divmod(h + k - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    """The n-th weekday of a month; n = -1 is the last one."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year: int, **names: int) -> Holidays:
    """Holidays by their distance from Easter Sunday, e.g. ``Good_Friday=-2``."""
    sunday = easter_sunday(year)
    return {sunday + timedelta(days=days): name.replace("_", " ") for name, days in names.items()}


def _add_substitute(days: Holidays, day: date, name: str) -> None:
    """Add a holiday; on a weekend or another holiday it moves to the next free weekday."""
    while day.weekday() >= SATURDAY or day in days:
        day += timedelta(days=1)
    days[day] = name


def _new_york(year: int) -> Holidays:
    days = {
        _nth(year, 2, MONDAY, 3): "Presidents' Day",
        _nth(year, 5, MONDAY, -1): "Memorial Day",
        _nth(year, 9, MONDAY, 1): "Labor Day",
        _nth(year, 11, THURSDAY, 4): "Thanksgiving",
        **_easter(year, Good_Friday=-2),
    }
    # The strategies are tested on decades in which the exchange was still open on these days
    if year >= 1998:
        days[_nth(year, 1, MONDAY, 3)] = "Martin Luther King Day"
    for month, day, name in ((1, 1, "New Year's Day"), (6, 19, "Juneteenth"),
                             (7, 4, "Independence Day"), (12, 25, "Christmas Day")):
        if name == "Juneteenth" and year < 2022:
            continue
        actual = date(year, month, day)
        # A New Year's Day on a Saturday is not made up for on the last day of the old year
        if actual.weekday() == SATURDAY and month != 1:
            actual -= timedelta(days=1)
        elif actual.weekday() == SUNDAY:
            actual += timedelta(days=1)
        days[actual] = name
    return days


def _london(year: int) -> Holidays:
    days = {
        _nth(year, 5, MONDAY, 1): "Early May Bank Holiday",
        _nth(year, 5, MONDAY, -1): "Spring Bank Holiday",
        _nth(year, 8, MONDAY, -1): "Summer Bank Holiday",
        **_easter(year, Good_Friday=-2, Easter_Monday=1),
    }
    _add_substitute(days, date(year, 1, 1), "New Year's Day")
    _add_substitute(days, date(year, 12, 25), "Christmas Day")
    _add_substitute(days, date(year, 12, 26), "Boxing Day")
    return days


def _paris(year: int) -> Holidays:
    return {
        date(year, 1, 1): "New Year's Day",
        date(year, 5, 1): "Labour Day",
        date(year, 12, 25): "Christmas Day",
        date(year, 12, 26): "Boxing Day",
        **_easter(year, Good_Friday=-2, Easter_Monday=1),
    }


def _frankfurt(year: int) -> Holidays:
    return {**_paris(year), date(year, 12, 24): "Christmas Eve", date(year, 12, 31): "New Year's Eve"}


def _zurich(year: int) -> Holidays:
    return {
        **_frankfurt(year),
        date(year, 1, 2): "Berchtold's Day",
        date(year, 8, 1): "National Day",
        **_easter(year, Ascension_Day=39, Whit_Monday=50),
    }


def _tokyo(year: int) -> Holidays:
    # Equinox formula of the Japanese calendar, valid from 1980 to 2099
    drift = 0.242194 * (year - 1980) - (year - 1980) // 4
    days = {
        date(year, 1, 1): "New Year's Day",
        _nth(year, 1, MONDAY, 2): "Coming of Age Day",
        date(year, 2, 11): "National Foundation Day",
        date(year, 2, 23): "Emperor's Birthday",
        date(year, 3, int(20.8431 + drift)): "Vernal Equinox Day",
        date(year, 4, 29): "Showa Day",
        date(year, 5, 3): "Constitution Day",
        date(year, 5, 4): "Greenery Day",
        date(year, 5, 5): "Children's Day",
        _nth(year, 7, MONDAY, 3): "Marine Day",
        date(year, 8, 11): "Mountain Day",
        _nth(year, 9, MONDAY, 3): "Respect for the Aged Day",
        date(year, 9, int(23.2488 + drift)): "Autumnal Equinox Day",
        _nth(year, 10, MONDAY, 2): "Sports Day",
        date(year, 11, 3): "Culture Day",
        date(year, 11, 23): "Labour Thanksgiving Day",
    }
    for day in sorted(days):
        if day.weekday() == SUNDAY:  # a Saturday is not made up for
            _add_substitute(days, day, f"{days[day]} (observed)")
        if day + timedelta(days=2) in days:  # a day between two holidays is one, too
            days.setdefault(day + timedelta(days=1), "Citizens' Holiday")
    # The exchange itself is closed around New Year
    return {**days, date(year, 1, 2): "New Year", date(year, 1, 3): "New Year",
            date(year, 12, 31): "New Year's Eve"}


def _hong_kong(year: int) -> Holidays:
    days = _easter(year, Good_Friday=-2, Easter_Monday=1)
    for month, day, name in ((1, 1, "New Year's Day"), (5, 1, "Labour Day"),
                             (7, 1, "Establishment Day"), (10, 1, "National Day"),
                             (12, 25, "Christmas Day"), (12, 26, "Boxing Day")):
        actual = date(year, month, day)
        if actual.weekday() == SUNDAY or actual in days:
            _add_substitute(days, actual, name)
        else:
            days[actual] = name
    return days | _listed("HKG", year)


def _shanghai(year: int) -> Holidays:
    return {date(year, 1, 1): "New Year's Day", date(year, 5, 1): "Labour Day",
            **{date(year, 10, day): "National Day" for day in range(1, 8)},
            **_listed("SHA", year)}


def _new_york_early(day: date) -> str | None:
    after_thanksgiving = _nth(day.year, 11, THURSDAY, 4) + timedelta(days=1)
    return "13:00" if day == after_thanksgiving or (day.month, day.day) in {(7, 3), (12, 24)} else None


def _last_trading_day_before(day: date, month: int, last: int) -> bool:
    """Whether ``day`` is the last weekday up to the given day of the month."""
    end = date(day.year, month, last)
    return day == end - timedelta(days=max(0, end.weekday() - 4))


def _london_early(day: date) -> str | None:
    return "12:30" if any(_last_trading_day_before(day, 12, d) for d in (24, 31)) else None


def _paris_early(day: date) -> str | None:
    return "14:05" if (day.month, day.day) in {(12, 24), (12, 31)} else None


def _hong_kong_early(day: date) -> str | None:
    if (day.month, day.day) in {(12, 24), (12, 31)}:
        return "12:00"
    return _yearly_lists()["HKG"]["years"].get(str(day.year), {}).get("early", {}).get(day.isoformat())


def _frankfurt_early(day: date) -> str | None:
    return "14:00" if _last_trading_day_before(day, 12, 30) else None


@dataclass(frozen=True)
class Exchange:
    code: str  # short label in the top bar
    city: str
    name: str
    timezone: str
    hours: Hours  # local time; the gap between two sessions is the lunch break
    index_symbol: str  # on Yahoo Finance
    index_name: str
    holidays: Callable[[int], Holidays]
    early_close: Callable[[date], str | None] = lambda day: None
    extended: Hours = ()  # start of the pre-market and end of the after-hours trading
    pinned: bool = False  # shown in the top bar itself
    note: str = ""


EXCHANGES = (
    Exchange("NYC", "New York", "NYSE / Nasdaq", "America/New_York", (("09:30", "16:00"),),
             "^GSPC", "S&P 500", _new_york, _new_york_early, extended=(("04:00", "20:00"),), pinned=True),
    Exchange("LON", "London", "London Stock Exchange", "Europe/London", (("08:00", "16:30"),),
             "^FTSE", "FTSE 100", _london, _london_early, pinned=True),
    Exchange("FRA", "Frankfurt", "Xetra", "Europe/Berlin", (("09:00", "17:30"),),
             "^GDAXI", "DAX", _frankfurt, _frankfurt_early, pinned=True),
    Exchange("PAR", "Paris", "Euronext", "Europe/Paris", (("09:00", "17:30"),),
             "^FCHI", "CAC 40", _paris, _paris_early),
    Exchange("ZRH", "Zurich", "SIX Swiss Exchange", "Europe/Zurich", (("09:00", "17:30"),),
             "^SSMI", "SMI", _zurich),
    Exchange("TYO", "Tokyo", "Tokyo Stock Exchange", "Asia/Tokyo",
             (("09:00", "11:30"), ("12:30", "15:30")), "^N225", "Nikkei 225", _tokyo, pinned=True),
    Exchange("HKG", "Hong Kong", "HKEX", "Asia/Hong_Kong",
             (("09:30", "12:00"), ("13:00", "16:00")), "^HSI", "Hang Seng", _hong_kong, _hong_kong_early,
             note=_lunar_note("HKG")),
    Exchange("SHA", "Shanghai", "Shanghai Stock Exchange", "Asia/Shanghai",
             (("09:30", "11:30"), ("13:00", "15:00")), "000001.SS", "SSE Composite", _shanghai,
             note=_lunar_note("SHA")),
)


def phases_of(exchange: Exchange, day: date) -> list[tuple[str, str, str]]:
    """Phases of a day as (kind, start, end) in local time; empty if the exchange is closed."""
    if day.weekday() >= SATURDAY or day in exchange.holidays(day.year):
        return []
    early = exchange.early_close(day)
    sessions = [(start, min(end, early) if early else end)
                for start, end in exchange.hours if not early or start < early]
    phases = []
    for index, (start, end) in enumerate(sessions):
        if index:
            phases.append(("break", sessions[index - 1][1], start))
        phases.append(("open", start, end))
    for start, end in exchange.extended:
        phases.insert(0, ("pre", start, sessions[0][0]))
        phases.append(("post", sessions[-1][1], "17:00" if early else end))
    return phases


@lru_cache(maxsize=4096)
def new_york_close(day: date) -> datetime:
    """Close in New York, which is early on some days; the usual time on days without a session."""
    exchange = EXCHANGES[0]
    ends = [end for kind, _, end in phases_of(exchange, day) if kind == "open"]
    return datetime.combine(day, time.fromisoformat(ends[-1] if ends else exchange.hours[-1][1]), ZoneInfo(exchange.timezone))


def last_close(exchange: Exchange, now: datetime) -> datetime | None:
    """End of the last regular session; None while the exchange trades or has its lunch break."""
    zone = ZoneInfo(exchange.timezone)
    today = now.astimezone(zone).date()
    for offset in range(DAYS_AHEAD):
        day = today - timedelta(days=offset)
        sessions = [[datetime.combine(day, time.fromisoformat(clock), zone) for clock in (start, end)]
                    for kind, start, end in phases_of(exchange, day) if kind == "open"]
        if sessions and now >= sessions[0][0]:
            return sessions[-1][1] if now >= sessions[-1][1] else None
    return None


def last_session_day(exchange: Exchange, now: datetime) -> date:
    """Day of the last finished regular session."""
    zone = ZoneInfo(exchange.timezone)
    closed = last_close(exchange, now)
    if closed is None:  # it trades: the day before this session
        midnight = datetime.combine(now.astimezone(zone).date(), time(), zone)
        closed = last_close(exchange, midnight)
    return closed.astimezone(zone).date()


def special_days(exchange: Exchange, start: date, days: int) -> list[tuple[date, str]]:
    """Holidays and shortened days of an exchange, without weekends."""
    special = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        if day.weekday() >= SATURDAY:
            continue
        if name := exchange.holidays(day.year).get(day):
            special.append((day, f"Closed: {name}"))
        elif early := exchange.early_close(day):
            special.append((day, f"Closes early at {early}"))
    return special


def upcoming_events(now: datetime, limit: int = 5) -> list[dict]:
    """The next holidays and shortened days; exchanges with the same one share an entry."""
    events: dict[tuple[date, str], list[str]] = {}
    for exchange in EXCHANGES:
        today = now.astimezone(ZoneInfo(exchange.timezone)).date()
        for entry in special_days(exchange, today, EVENT_DAYS_AHEAD):
            events.setdefault(entry, []).append(exchange.city)
    return [{"date": day.isoformat(), "text": text, "cities": ", ".join(cities)}
            for (day, text), cities in sorted(events.items())[:limit]]


def market_schedule(now: datetime) -> list[dict]:
    """Phases of every exchange from yesterday on, for assets/market_clock.js.

    Times are milliseconds since 1970, so the browser needs no rules of its own.
    """
    schedule = []
    for exchange in EXCHANGES:
        zone = ZoneInfo(exchange.timezone)
        today = now.astimezone(zone).date()
        phases, holidays = [], {}
        for offset in range(-1, DAYS_AHEAD + 1):
            day = today + timedelta(days=offset)
            if name := exchange.holidays(day.year).get(day):
                holidays[day.isoformat()] = name
            for kind, start, end in phases_of(exchange, day):
                start_ms, end_ms = (
                    int(datetime.combine(day, time.fromisoformat(clock), zone).timestamp() * 1000)
                    for clock in (start, end)
                )
                phases.append([kind, start_ms, end_ms])
        schedule.append({
            "code": exchange.code, "city": exchange.city, "name": exchange.name,
            "tz": exchange.timezone, "pinned": exchange.pinned, "note": exchange.note,
            "index": exchange.index_name,
            "hours": ", ".join(f"{start}–{end}" for start, end in exchange.hours),
            "phases": phases, "holidays": holidays,
        })
    return schedule
