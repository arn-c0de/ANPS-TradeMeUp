"""When the strategies trade: times of the day, fixed days of the year, and days around events.

The times and days repeat what ``entry`` and ``exit`` of a strategy in ``config/strategies/`` say.
Strategies that wait for a pattern or for news have no dates; see :func:`undated`.
"""
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from src.services.event_calendar import close_of, economic_events, expiry_day
from src.services.market_hours import EXCHANGES, phases_of
from src.strategies.catalog import load_strategies
from src.strategies.outlook import TOO_FREQUENT, sessions, windows
from src.strategies.rules import CALENDAR, RULES

_NEW_YORK = next(exchange for exchange in EXCHANGES if exchange.code == "NYC")
_ZONE = ZoneInfo(_NEW_YORK.timezone)
_MARGIN = timedelta(days=45)  # enough for a whole month before and after a period
REPORT_MARGIN = timedelta(days=21)  # the strategies around a report begin and end within this time

# Entry from, entry until, out by; in New York. None is the close, which can be early.
INTRADAY: dict[str, tuple[str, str | None, str | None]] = {
    "gap_and_go": ("09:30", "10:00", "10:00"),
    "red_to_green": ("09:30", None, None),
    "harmonic_ab_cd_reversal": ("09:30", "15:55", "15:55"),
    "order_book_queue_imbalance_scalp": ("09:30", None, None),
    "luld_halt_resumption_continuation": ("09:30", None, None),
    "opening_range_breakout": ("09:35", None, None),
    "intraday_news_catalyst_momentum": ("09:40", "15:15", "15:55"),
    "relative_volume_momentum_breakout": ("09:45", "11:30", "12:00"),
    "ema_first_pullback": ("09:45", "12:00", "12:30"),
    "classic_pivot_point_bounce": ("09:45", "14:30", "15:55"),
    "session_vwap_first_pullback": ("10:00", "11:30", "15:55"),
    "vwap_band_reversion": ("10:00", "15:00", "15:30"),
    "intraday_relative_strength": ("10:00", "15:00", "15:30"),
    "parabolic_lower_high_short": ("10:00", "15:00", "15:55"),
    "short_squeeze_momentum_long": ("10:00", "14:30", "15:55"),
    "bollinger_band_reentry_scalp": ("10:00", "15:30", "15:40"),
    "market_profile_value_area_rotation": ("10:30", "14:30", "15:55"),
    "initial_balance_failed_extension": ("10:30", "12:00", "15:55"),
    "opening_gap_fade": ("10:30", "12:00", None),
    "lunch_time_spike_fade": ("11:00", "13:00", "13:15"),
    "power_hour_breakout": ("15:00", "15:45", "15:59"),
    "last_half_hour_momentum": ("15:30", "15:30", None),
    "closing_auction_imbalance_follow": ("15:55", "15:58", None),
}
_FULL_SESSIONS_ONLY = frozenset({"power_hour_breakout", "last_half_hour_momentum", "closing_auction_imbalance_follow"})
_ANCHORED_VWAP = "anchored_vwap_confluence_reclaim"
_ANCHORED_HOURS = ("09:45", "15:00", "15:55")

_RANKED = "Ranks the stocks by the last close and trades at the open"
_FIRST_OF_MONTH = {
    "sector_momentum_rotation": "Ranks the sector funds by the last close and trades at the open",
    "cross_sectional_momentum_12_1": _RANKED,
    "fifty_two_week_high_momentum": _RANKED,
    "time_series_momentum_12_month": "Compares every stock with its price a year ago and trades at the open",
    "monthly_floor_pivot_reclaim": "New levels from the high, low and close of the previous month",
    "dollar_cost_averaging": "Day for the next installment",
}
_LAST_OF_MONTH = {
    "betting_against_beta": "New ranking by beta at the close",
    "max_daily_return_lottery": "New ranking by the best day of the month at the close",
    "threshold_portfolio_rebalancing": "Check at the close whether stocks are still 55 to 65%; trade on the next session",
}
_JUNE = "New portfolios for a year, at the close of June"
# (month, last session instead of the first): strategy and what it does
_YEARLY = {
    (1, False): {"dogs_of_the_dow": "Buys the ten highest dividend yields of the Dow Jones for a year"},
    (1, True): {"january_small_cap_effect": "Sells the small-cap fund at the close",
                "dividend_aristocrats_growth": "New selection for a year, in equal amounts"},
    (4, True): {"dividend_aristocrats_growth": "Back to equal amounts"},
    (6, True): dict.fromkeys(("book_to_market_value", "gross_profitability_quality", "small_minus_big_size"), _JUNE),
    (7, True): {"dividend_aristocrats_growth": "Back to equal amounts"},
    (10, True): {"dividend_aristocrats_growth": "Back to equal amounts"},
    (12, True): {"january_small_cap_effect": "Buys a small-cap fund at the close, until the end of January"},
}
_FIRST_OF_QUARTER = {"low_volatility_portfolio": "Ranks the stocks by their volatility and trades at the open"}
_FIRST_OF_WEEK = {
    "weekly_short_term_reversal": "Buys the losers and sells the winners of last week at the open",
    "weekly_news_sentiment_momentum": "Buys the stocks with the best news of last week and sells those with the worst",
}
_EXPIRY = {
    "monthly_covered_call": "Sells the call of the next month in the last half hour",
    "cash_secured_put": "Sells the put of the next month",
    "short_iron_condor": "Opens the condor of the next month",
    "protective_put": "Replaces the expiring put",
    "equity_collar": "Rolls the call, and every quarter the put",
}
_QUARTERLY_EXPIRY = {"sp500_equal_weight": "Back to equal amounts at the close"}
_PRE_FOMC = "pre_fomc_drift"
_AROUND_REPORTS = ("pre_earnings_run_up", "long_earnings_straddle", "post_earnings_announcement_drift", _ANCHORED_VWAP)


@dataclass(frozen=True)
class Slot:
    """Something a strategy does at a known time."""
    strategy_id: str
    at: datetime
    title: str
    detail: str
    until: datetime | None = None
    out_by: datetime | None = None  # of a day trade
    routine: bool = False  # every day or week, which would hide everything else
    companies: tuple[tuple[str, str], ...] = ()


def _at(day: date, clock: str) -> datetime:
    return datetime.combine(day, time.fromisoformat(clock), _ZONE)


def session_hours(day: date) -> tuple[datetime, datetime] | None:
    """Open and close in New York; None without a session."""
    return next(((_at(day, start), _at(day, end)) for kind, start, end in phases_of(_NEW_YORK, day)
                 if kind == "open"), None)


def _name(strategy_id: str) -> str:
    return load_strategies()[strategy_id].name


def _trade_window(strategy_id: str, day: date, hours: tuple[str, str | None, str | None]) -> Slot | None:
    """Entry times of a day trade, cut off at the close; None if the day is too short."""
    session = session_hours(day)
    if session is None:
        return None
    close = session[1]
    start, until, out_by = (close if clock is None else _at(day, clock) for clock in hours)
    if start >= close or (strategy_id in _FULL_SESSIONS_ONLY and close < _at(day, _NEW_YORK.hours[-1][1])):
        return None
    return Slot(strategy_id, start, _name(strategy_id), "", min(until, close), min(out_by, close), routine=True)


def _between(start: date, end: date) -> list[date]:
    return [day.date() for day in sessions(start, end)]


def day_trades(start: date, end: date) -> list[Slot]:
    """Times at which the day trading strategies look for an entry, on every session in New York."""
    found = (_trade_window(name, day, hours) for day in _between(start, end) for name, hours in INTRADAY.items())
    return [slot for slot in found if slot]


def _calendar_effects(start: date, end: date) -> list[Slot]:
    slots = []
    for window in windows(start, end):
        name = _name(window.strategy_id)
        slots += [Slot(window.strategy_id, close_of(window.buy), f"{name} begins",
                       f"The strategy buys at the close and sells on {window.sell:%d %b}"),
                  Slot(window.strategy_id, close_of(window.sell), f"{name} ends", "The strategy sells at the close")]
    for day in _between(start, end):
        slots.append(Slot("overnight_effect", close_of(day), _name("overnight_effect"),
                          "Buys the S&P 500 fund at the close and sells it at the next open", routine=True))
        if day.weekday() == 4 and session_hours(day + timedelta(days=3)):
            slots.append(Slot("monday_weekend_effect", close_of(day), _name("monday_weekend_effect"),
                              "Sells the S&P 500 fund short until the next close", routine=True))
    return slots


def _regular_days(start: date, end: date) -> list[Slot]:
    """Reviews by month, quarter, year and week, and rolls of options."""
    days = _between(start - _MARGIN, end + _MARGIN)
    slots = []

    def add(day: date, actions: dict[str, str], at_open: bool, routine: bool = False) -> None:
        at = _at(day, "09:30") if at_open else session_hours(day)[1]
        slots.extend(Slot(name, at, _name(name), detail, routine=routine) for name, detail in actions.items())

    for before, day, after in zip(days, days[1:], days[2:], strict=False):
        if before.month != day.month:
            add(day, _FIRST_OF_MONTH, True)
            add(day, _YEARLY.get((day.month, False), {}), True)
            if day.month in (1, 4, 7, 10):
                add(day, _FIRST_OF_QUARTER, True)
        if day.month != after.month:
            add(day, _LAST_OF_MONTH, False)
            add(day, _YEARLY.get((day.month, True), {}), False)
        if before.isocalendar()[:2] != day.isocalendar()[:2]:
            add(day, _FIRST_OF_WEEK, True, routine=True)
        if day == expiry_day(day.year, day.month):
            add(day, _EXPIRY, False)
            if day.month in (3, 6, 9, 12):
                add(day, _QUARTERLY_EXPIRY, False)
    return slots


def _before_the_fed(start: date, end: date) -> list[Slot]:
    slots, name = [], _name(_PRE_FOMC)
    for event in economic_events(start - _MARGIN, end + _MARGIN):
        if event.title != "Fed rate decision":
            continue
        decision = event.at.astimezone(_ZONE)
        sale = decision - timedelta(minutes=1)
        purchase = datetime.combine(_between(decision.date() - timedelta(days=7), decision.date())[-2], sale.time(), _ZONE)
        slots += [Slot(_PRE_FOMC, purchase, f"{name} begins", "Buys an S&P 500 fund a day before the decision"),
                  Slot(_PRE_FOMC, sale, f"{name} ends", "Sells a minute before the decision")]
    return slots


@lru_cache(maxsize=16)
def _dated(start: date, end: date) -> tuple[Slot, ...]:
    found = (*_calendar_effects(start, end), *_regular_days(start, end), *_before_the_fed(start, end))
    return tuple(slot for slot in found if start <= slot.at.date() <= end)


def dated_trades(start: date, end: date) -> list[Slot]:
    """What the strategies with fixed days do from ``start`` to ``end``, by the date in New York."""
    return list(_dated(start, end))


def trades_around_reports(reports: Iterable[tuple[str, str, datetime]], start: date, end: date) -> list[Slot]:
    """What strategies do before and after quarterly reports: (symbol, name, time of the report).

    Companies for which a strategy does the same on the same day share a slot.
    """
    days = _between(start - 2 * REPORT_MARGIN, end + 2 * REPORT_MARGIN)
    shared: dict[Slot, list[tuple[str, str]]] = defaultdict(list)

    def add(strategy_id: str, place: int, at_open: bool, action: str, detail: str, company: tuple[str, str]) -> None:
        day = days[place]
        at = _at(day, "09:30") if at_open else session_hours(day)[1]
        shared[Slot(strategy_id, at, f"{_name(strategy_id)}: {action}", detail)].append(company)

    for symbol, name, at in reports:
        company, released = (symbol, name), at.astimezone(_ZONE)
        place = bisect_left(days, released.date())
        if not 11 <= place < len(days) - 7:
            continue
        session = session_hours(days[place])
        # The first session whose close, and the first whose open, comes after the report
        closing = place + (released >= session[1])
        opening = place + (released >= session[0])
        run_up, straddle, drift = _AROUND_REPORTS[:3]
        add(run_up, place - 10, True, "entry day", "Would buy ten sessions before the report, but only if options expect a large move, "
                                                "which is not checked here", company)
        add(run_up, place - 1, False, "exit day", "Sells at the close before the report", company)
        add(straddle, closing - 3, False, "entry day", "Buys a call and a put at the close, before the report", company)
        add(straddle, closing + 1, False, "exit day", "Sells the call and the put at the close", company)
        add(drift, opening, True, "entry day", "Buys after a large positive surprise, sells short after a large negative one, "
                                             "for up to 60 sessions", company)
        if not session[0] <= released < session[1]:  # only after reports outside of the trading hours
            for later in range(1, 6):
                if slot := _trade_window(_ANCHORED_VWAP, days[opening + later], _ANCHORED_HOURS):
                    shared[slot].append(company)
    return [replace(slot, companies=tuple(companies)) for slot, companies in shared.items()
            if start <= slot.at.date() <= end]


@lru_cache(maxsize=1)
def dated() -> frozenset[str]:
    """Strategies with times or days of their own."""
    lists = (_FIRST_OF_MONTH, _LAST_OF_MONTH, *_YEARLY.values(), _FIRST_OF_QUARTER, _FIRST_OF_WEEK, _EXPIRY,
             _QUARTERLY_EXPIRY, INTRADAY, _AROUND_REPORTS, (_PRE_FOMC,), TOO_FREQUENT)
    return frozenset(name for names in lists for name in names) | {
        name for name, rule in RULES.items() if rule.kind == CALENDAR}


def undated() -> list[str]:
    """Strategies that can never be in the calendar: no dates, and no rule that gives signals."""
    return [name for name in load_strategies() if name not in dated() and name not in RULES]
