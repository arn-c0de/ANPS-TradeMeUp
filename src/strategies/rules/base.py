"""Register of the testable rules.

A rule says on which days a strategy buys (1) or sells short (-1). Four kinds:

* ``price_rule``: reads finished daily bars. The signal of a day is traded at the next open.
* ``rank_rule``: the same, but compares the closes of all stocks with each other (one column each).
* ``open_rule``: may also use the open of the day itself, and is traded at that open.
* ``calendar_rule``: reads only the trading days, which are known in advance. It is traded
  on the whole market, at the close of the day it names.

The docstring of a rule is shown to the user. ``hold`` is the number of sessions until the sale at the close.
"""
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd

# Sessions a monthly rule holds. February has no more, and a position that still
# runs at the next change would take the place of the new one.
SHORTEST_MONTH = 19

PRICE, RANK, OPEN, CALENDAR = "price", "rank", "open", "calendar"


@dataclass(frozen=True)
class Rule:
    strategy_id: str
    kind: str
    hold: int
    signal: Callable[[pd.DataFrame], pd.Series]
    tested_as: str  # for the user: what exactly is tested, as it can be simpler than the strategy
    overnight: bool = False  # sells at the next open instead of a close

    def by_entry_day(self, bars: dict[str, pd.DataFrame], days: pd.DatetimeIndex) -> pd.DataFrame:
        """1, -1 or 0 per day and stock on which the strategy would trade, without looking ahead."""
        if self.kind == RANK:
            closes = pd.DataFrame({symbol: frame["Close"] for symbol, frame in bars.items()}).reindex(days)
            signals = self.signal(closes)
        elif self.kind == CALENDAR:
            signal = self.signal(pd.DataFrame(index=days))
            signals = pd.DataFrame(dict.fromkeys(bars, signal))
        else:
            signals = pd.DataFrame({symbol: self._shifted(self.signal(frame)) for symbol, frame in bars.items()
                                    if len(frame)})
        signals = signals.reindex(index=days, columns=list(bars)).astype(float).fillna(0.0)
        return signals.shift(1, fill_value=0.0) if self.kind == RANK else signals

    def _shifted(self, signal: pd.Series) -> pd.Series:
        # By the bars of the stock itself: its next session, not the next of the market
        return signal.astype(float).shift(1) if self.kind == PRICE else signal.astype(float)

    def positions(self, entries: pd.DataFrame) -> pd.DataFrame:
        """What the strategy holds on every day: its last trade for ``hold`` sessions."""
        held = entries.where(entries != 0)
        return (held.ffill(limit=self.hold - 1) if self.hold > 1 else held).fillna(0.0)


RULES: dict[str, Rule] = {}


def _register(kind: str, strategy_id: str, hold: int, **options):
    def decorator(function):
        if strategy_id in RULES:
            raise ValueError(f"two rules for {strategy_id}")
        if not function.__doc__:
            raise ValueError(f"the rule for {strategy_id} has to say in its docstring what it tests")
        text = " ".join(function.__doc__.split())
        RULES[strategy_id] = Rule(strategy_id, kind, hold, function, text, **options)
        return function
    return decorator


def price_rule(strategy_id: str, hold: int):
    return _register(PRICE, strategy_id, hold)


def rank_rule(strategy_id: str, hold: int):
    return _register(RANK, strategy_id, hold)


def open_rule(strategy_id: str, hold: int = 1):
    return _register(OPEN, strategy_id, hold)


def calendar_rule(strategy_id: str, hold: int, overnight: bool = False):
    return _register(CALENDAR, strategy_id, hold, overnight=overnight)


def long_short(up: pd.Series, down: pd.Series | None = None) -> pd.Series:
    """1 where ``up`` holds, -1 where ``down`` does."""
    signal = up.fillna(False).astype(float)
    return signal if down is None else signal - down.fillna(False).astype(float)


def starts(condition: pd.Series) -> pd.Series:
    """Days on which a condition becomes true."""
    condition = condition.fillna(False).astype(bool)
    return condition & ~condition.shift(1, fill_value=False)
