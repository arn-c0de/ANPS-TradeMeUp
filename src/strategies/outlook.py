"""What the rules say now: signals of the last close, and the next days of the calendar effects.

Nothing here is a recommendation; what the rules achieved in the past is in ``comparison.py``.
"""
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

import pandas as pd

from src.services.market_hours import EXCHANGES
from src.strategies.rules import CALENDAR, OPEN, RULES

_NEW_YORK = next(exchange for exchange in EXCHANGES if exchange.code == "NYC")
# They trade every day or every week, which would fill a calendar
TOO_FREQUENT = frozenset({"overnight_effect", "monday_weekend_effect"})
_MAX_GAP = 4  # sessions between trades that belong to one position, as months differ in length


@dataclass(frozen=True)
class Window:
    """A calendar effect from the purchase to the sale, both at the close."""
    strategy_id: str
    buy: date
    sell: date


def sessions(start: date, end: date) -> pd.DatetimeIndex:
    """Trading days in New York."""
    days = pd.bdate_range(start, end)
    return days[[day.date() not in _NEW_YORK.holidays(day.year) for day in days]].as_unit("ns")


def next_session(day: date) -> pd.Timestamp:
    return sessions(day + timedelta(days=1), day + timedelta(days=14))[0]


def _as_described(name: str, buy: date, sell: date) -> Window:
    """The window with the days that the strategy names, where the test holds a fixed number of sessions."""
    if name in ("options_expiration_week", "triple_witching"):  # from the last session before that week
        monday = sell - timedelta(days=sell.weekday())
        buy = sessions(monday - timedelta(days=7), monday - timedelta(days=1))[-1].date()
    elif name == "sell_in_may":
        sell = sessions(date(sell.year, 4, 1), date(sell.year, 4, 30))[-1].date()
    return Window(name, buy, sell)


@lru_cache(maxsize=8)
def _windows_of(year: int) -> tuple[Window, ...]:
    """Windows that are bought in the year."""
    days = sessions(date(year - 1, 9, 1), date(year + 1, 8, 31))
    found = []
    for name, rule in RULES.items():
        if rule.kind != CALENDAR or name in TOO_FREQUENT:
            continue
        entries = rule.by_entry_day({"": pd.DataFrame(index=days)}, days)[""].to_numpy()
        spans: list[list[int]] = []
        for place in entries.nonzero()[0]:
            sale = min(place + rule.hold, len(days) - 1)
            if spans and place - spans[-1][1] <= _MAX_GAP and rule.hold > _MAX_GAP * 2:
                spans[-1][1] = sale
            else:
                spans.append([place, sale])
        found += [_as_described(name, days[buy].date(), days[sell].date()) for buy, sell in spans if days[buy].year == year]
    return tuple(found)


def windows(start: date, end: date) -> list[Window]:
    """Windows of the calendar effects that touch the period, by their purchase."""
    found = (window for year in range(start.year - 1, end.year + 1) for window in _windows_of(year))
    return sorted((window for window in found if window.buy <= end and window.sell >= start),
                  key=lambda window: (window.buy, window.strategy_id))


def next_windows(today: date) -> dict[str, Window]:
    """The running or next window of each calendar effect."""
    found: dict[str, Window] = {}
    for window in windows(today, today + timedelta(days=370)):
        found.setdefault(window.strategy_id, window)
    return found


def current_signals(stocks: dict[str, pd.DataFrame], last: date, strategies: Collection[str] | None = None) -> dict:
    """Stocks each rule would trade at the open after the session ``last``, and those it still holds then.

    Stocks without a bar of that session are left out. Rules that need the open itself cannot say so before.
    """
    newest, following = pd.Timestamp(last), next_session(last)
    # An empty bar for the next session: the rules name the day of the trade, which has no prices yet
    bars = {}
    for symbol, frame in stocks.items():
        frame = frame[frame.index <= newest]
        if len(frame) and frame.index[-1] == newest:
            bars[symbol] = frame.reindex(frame.index.append(pd.DatetimeIndex([following])))
    rows = {}
    if bars:
        days = pd.DatetimeIndex(sorted(set().union(*(frame.index for frame in bars.values())))).as_unit("ns")
        for name, rule in RULES.items():
            if rule.kind in (CALENDAR, OPEN) or (strategies is not None and name not in strategies):
                continue
            entries = rule.by_entry_day(bars, days)
            new, held = entries.iloc[-1], rule.positions(entries).iloc[-1]
            rows[name] = {"buy": sorted(new.index[new > 0]), "short": sorted(new.index[new < 0]),
                          "held": int(((held != 0) & (new == 0)).sum())}
    return {"as_of": last.isoformat(), "trade_on": f"{following:%Y-%m-%d}", "stocks": len(bars), "rows": rows}
