"""Certainty of average returns per trade.

Trades of one day move together and holding periods overlap, so whole blocks of days are
drawn. Many strategies are tried at once: the intervals widen with their number, or the
best of them would look good by chance alone.
"""
import math
from functools import lru_cache

import numpy as np
import pandas as pd
from scipy.stats import t as student_t

ROUNDS = 1000
MIN_TRADES, MIN_DAYS = 100, 20
MIN_PERIODS = 4  # blocks
BASIS_POINTS = 10_000


@lru_cache(maxsize=8)
def _starts(length: int, block: int) -> np.ndarray:
    """First day of every block, one row per round. Many strategies share the same days, so they are kept."""
    rng = np.random.default_rng(7)  # the same data must give the same answer
    starts = rng.integers(length, size=(ROUNDS, math.ceil(length / block)))
    starts.flags.writeable = False
    return starts


def _resampled(values: np.ndarray, block: int) -> np.ndarray:
    """Sum of ``values`` over the days of each round.

    A block runs on at the first day when it reaches the end, and the last one is cut so
    that a round has as many days as the data. The sums per block are worked out once.
    """
    length, starts = len(values), _starts(len(values), block)
    until = np.concatenate([[0.0], np.cumsum(np.concatenate([values, values[:block]]))])
    rest = length - (starts.shape[1] - 1) * block
    whole, cut = (until[size:size + length] - until[:length] for size in (block, rest))
    return whole[starts[:, :-1]].sum(axis=1) + cut[starts[:, -1]]


def _margin(samples: np.ndarray, length: int, block: int, tests: int) -> float:
    freedom = max(length / block - 1, 1)
    return float(np.nanstd(samples)) * float(student_t.ppf(1 - 0.025 / max(tests, 1), freedom))


def _block(length: int, sessions: int) -> int:
    return min(max(sessions, 1), max(length // MIN_PERIODS, 1))


def interval(total: np.ndarray, count: np.ndarray, sessions: int, tests: int = 1) -> tuple[float, float, float]:
    """Mean per trade and its 95% interval, from sum and number of the trades of each day."""
    block = _block(len(total), sessions)
    with np.errstate(invalid="ignore", divide="ignore"):
        samples = _resampled(total, block) / _resampled(count, block)
    center = total.sum() / count.sum()
    margin = _margin(samples, len(total), block, tests)
    return center, center - margin, center + margin


def difference(ours: tuple[np.ndarray, np.ndarray], others: tuple[np.ndarray, np.ndarray],
               sessions: int, tests: int = 1) -> tuple[float, float, float]:
    """How much more a trade of one group earns than one of the other, both on the same days."""
    length = len(ours[0])
    block = _block(length, sessions)
    with np.errstate(invalid="ignore", divide="ignore"):
        first, second = (_resampled(total, block) / _resampled(count, block) for total, count in (ours, others))
    center = ours[0].sum() / ours[1].sum() - others[0].sum() / others[1].sum()
    margin = _margin(first - second, length, block, tests)
    return center, center - margin, center + margin


def per_day(trades: pd.DataFrame, days: pd.Index, value: str = "net") -> tuple[np.ndarray, np.ndarray]:
    """Sum and number of the trades on each of ``days``."""
    grouped = trades.groupby("day")[value].agg(["sum", "count"]).reindex(days, fill_value=0)
    return grouped["sum"].to_numpy(float), grouped["count"].to_numpy(float)


def enough(trades: pd.DataFrame, sessions: int, min_trades: int = MIN_TRADES) -> bool:
    return len(trades) >= min_trades and trades["day"].nunique() >= max(MIN_DAYS, MIN_PERIODS * sessions)


def scorecard(trades: pd.DataFrame, days: pd.Index, sessions: int, tests: int = 1,
              min_trades: int = MIN_TRADES) -> dict:
    """Result of trades with the columns day, gross and net (fractions). Returns are in basis points."""
    if trades.empty:
        return {"trades": 0, "days": 0, "verdict": "no data"}
    center, low, high = interval(*per_day(trades, days), sessions, tests)
    middle = days[len(days) // 2]
    halves = [trades.loc[part, "net"].mean() for part in (trades["day"] < middle, trades["day"] >= middle)]
    if not enough(trades, sessions, min_trades):
        verdict = "too little data"
    elif low > 0 and all(half > 0 for half in halves):  # a half without trades is NaN
        verdict = "better than the market"
    elif high < 0:
        verdict = "worse than the market"
    else:
        verdict = "no evidence of an edge"
    return {
        "trades": len(trades), "days": int(trades["day"].nunique()),
        "hit_rate": round(float((trades["gross"] > 0).mean()), 3),
        "gross_bps": round(float(trades["gross"].mean()) * BASIS_POINTS, 1),
        "net_bps": round(center * BASIS_POINTS, 1),
        "net_bps_low": round(low * BASIS_POINTS, 1), "net_bps_high": round(high * BASIS_POINTS, 1),
        "halves_bps": [None if math.isnan(half) else round(float(half) * BASIS_POINTS, 1) for half in halves],
        "verdict": verdict,
    }
