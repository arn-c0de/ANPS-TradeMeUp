"""When to buy while prices are low: in steps, by how far a market is below its high.

Nobody knows the low in advance, so the money is split: an equal part at each step down.
In the past that brought less than buying everything at the first step, but lost less in
the bad cases (scripts/evaluate_entry_rule.py). Investing the rest after a fixed time was
tested and left out: it lost as much in the bad cases as buying everything at once. Knows
nothing about the portfolio except the figures passed to :func:`amount_due`.
"""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from datetime import date

import pandas as pd

from src.services.market_crisis import MAX_QUOTE_AGE_DAYS, STOCKS, index_closes

STEPS = (5, 10, 20, 30)  # percent below the high; an equal part of the money at each


@dataclass(frozen=True)
class Market:
    """An index, and what buying after its past falls brought: percent of all the money
    250 sessions after the first step, in its own currency and without dividends."""
    name: str
    since: int
    reached: tuple[int, ...]  # falls that got to each step
    all_average: float  # everything bought at the first step
    all_bad: float  # one in ten was worse
    steps_average: float
    steps_bad: float


# Results of scripts/evaluate_entry_rule.py --all, up to 2026
MARKETS = {
    "^GSPC": Market("S&P 500", 1950, (75, 27, 11, 6), 8.6, -9.9, 3.9, -3.4),
    "^NDX": Market("Nasdaq 100", 1985, (61, 35, 8, 4), 21.2, -23.4, 11.4, -11.2),
    "^RUT": Market("Russell 2000", 1987, (36, 19, 9, 7), 2.2, -13.6, 2.0, -4.9),
    "^STOXX": Market("STOXX Europe 600", 2004, (16, 6, 4, 2), 1.8, -13.4, 3.2, -5.1),
    "^GDAXI": Market("DAX", 1988, (39, 16, 8, 5), 8.4, -14.7, 4.4, -4.7),
    "^FTSE": Market("FTSE 100", 1984, (30, 15, 5, 3), 8.5, -7.4, 4.2, -1.6),
    "^N225": Market("Nikkei 225", 1965, (33, 15, 9, 2), 15.5, -8.6, 8.2, -1.1),
    "^HSI": Market("Hang Seng", 1987, (25, 14, 7, 6), -0.5, -38.1, -0.9, -29.2),
}

# The same script: average of the next 250 sessions for the two markets furthest below their
# high and the two closest to it, each month since 1988. A deep fall is no reason to prefer a market.
FALLEN_AVERAGE, NEAR_HIGH_AVERAGE = 6.8, 10.1
FALLEN_BETTER_YEARS, COMPARED_YEARS = 14, 38


@dataclass(frozen=True)
class Step:
    percent: int
    level: float  # of the index
    reached: date | None


@dataclass(frozen=True)
class Entry:
    """Where the index stands compared with its high, and which steps were reached since."""
    price: float
    day: date
    high: float
    high_day: date
    steps: tuple[Step, ...]

    @property
    def fall(self) -> float:
        """Percent below the high, as a positive number."""
        return (1 - self.price / self.high) * 100

    @property
    def started(self) -> date | None:
        """Day of the first step; None while prices are near their high."""
        return self.steps[0].reached

    @property
    def cheap(self) -> bool:
        """Whether the price is still at or below the first step: later, a missed step is not made up for."""
        return self.price <= self.steps[0].level

    @property
    def share(self) -> float:
        """Part of the money for the steps reached so far."""
        return sum(step.reached is not None for step in self.steps) / len(self.steps)

    @property
    def next_step(self) -> Step | None:
        return next((step for step in self.steps if step.reached is None), None)


def measure_entry(closes: pd.Series | None, today: date) -> Entry | None:
    """The state of the steps from daily closes, or None if they are missing or old."""
    if closes is None or closes.empty:
        return None
    if closes.index[-1] < pd.Timestamp(today) - pd.Timedelta(days=MAX_QUOTE_AGE_DAYS):
        return None
    high = float(closes.max())
    since = closes[closes[closes == high].index[-1]:]
    steps = []
    for percent in STEPS:
        level = high * (1 - percent / 100)
        below = since.index[since <= level]
        steps.append(Step(percent, level, below[0].date() if len(below) else None))
    return Entry(float(closes.iloc[-1]), closes.index[-1].date(), high, since.index[0].date(), tuple(steps))


def amount_due(entry: Entry, money: float, bought: float) -> float:
    """What to invest now. ``money`` is still there, ``bought`` was invested since the first step."""
    if not entry.cheap:
        return 0.0
    bought = max(bought, 0.0)
    return min(max(entry.share * (money + bought) - bought, 0.0), max(money, 0.0))


def load_closes(symbol: str = STOCKS) -> pd.Series | None:
    """All closes: the high can be many years old, as after 2000."""
    return index_closes(symbol, "max")


def load_entry(today: date, symbol: str = STOCKS) -> Entry | None:
    return measure_entry(load_closes(symbol), today)


def load_entries(today: date) -> dict[str, Entry | None]:
    """The state of every market by symbol."""
    with ThreadPoolExecutor(4, "market-entries") as pool:
        # The threads take over serve_stale() of the caller
        found = {symbol: pool.submit(copy_context().run, load_entry, today, symbol) for symbol in MARKETS}
        return {symbol: future.result() for symbol, future in found.items()}
