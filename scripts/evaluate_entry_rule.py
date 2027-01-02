#!/usr/bin/env python3
"""What buying in steps below the high would have brought, compared with other ways to buy.

Every way starts when US stocks first close the first step below their high. Money
that is not invested earns nothing, and dividends are left out. Needs no database.
--all measures every market and compares fallen markets with those near their high;
copy its results to src/services/market_entry.py.
"""
import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.market_crisis import STOCKS, index_closes
from src.services.market_entry import MARKETS, STEPS

DEADLINE_SESSIONS = 120  # half a year; the tested way that invests the rest then


def falls(prices: np.ndarray, first: float = STEPS[0]) -> list[tuple[int, float]]:
    """(position, high) of the first close ``first`` percent below each high."""
    found, high, waiting = [], prices[0], True
    for day, price in enumerate(prices):
        if price >= high:
            high, waiting = price, True
        elif waiting and price <= high * (1 - first / 100):
            found.append((day, high))
            waiting = False
    return found


def value_after(prices: np.ndarray, start: int, high: float, steps: tuple, deadline: int | None, sessions: int) -> float:
    """Value of 1 after ``sessions``, with an equal part bought at each step or at the deadline."""
    end, value = start + sessions, 0.0
    for step in steps:
        below = np.flatnonzero(prices[start:end + 1] <= high * (1 - step / 100))
        days = [start + int(below[0])] if len(below) else []
        if deadline is not None and deadline <= sessions:
            days.append(start + deadline)
        value += prices[end] / prices[min(days)] if days else 1.0
    return value / len(steps)


def count_reached(prices: np.ndarray, starts: list[tuple[int, float]]) -> tuple[int, ...]:
    """How many falls got to each step before the old high was reached again."""
    lows = []
    for day, high in starts:
        back = np.flatnonzero(prices[day:] >= high)
        lows.append(prices[day:day + back[0] if len(back) else len(prices)].min() / high)
    return tuple(sum(low <= 1 - step / 100 for low in lows) for step in STEPS)


def results_of(prices: np.ndarray, starts: list, steps: tuple, deadline: int | None, sessions: int) -> np.ndarray:
    """Gain of each fall in percent."""
    return np.array([value_after(prices, day, high, steps, deadline, sessions) - 1
                     for day, high in starts if day + sessions < len(prices)]) * 100


def compare_markets(closes: pd.DataFrame, sessions: int = 250, count: int = 2) -> pd.DataFrame:
    """Later gains of the markets furthest below their high and closest to it, month by month."""
    closes = closes.ffill()
    below, later = closes / closes.cummax() - 1, (closes.shift(-sessions) / closes - 1) * 100
    rows = {}
    for day in closes.groupby(closes.index.to_period("M")).tail(1).index:
        ranked = below.loc[day][later.loc[day].notna()].sort_values().index
        if len(ranked) > 2 * count:
            rows[day] = later.loc[day, ranked[:count]].mean(), later.loc[day, ranked[-count:]].mean()
    return pd.DataFrame.from_dict(rows, orient="index", columns=["fallen", "near_high"])


def measure_all() -> int:
    """Print what MARKETS and the comparison below it consist of."""
    series = {}
    for symbol, market in MARKETS.items():
        closes = index_closes(symbol, "max")
        if closes is None:
            print(f"No prices of {symbol}", file=sys.stderr)
            return 1
        series[symbol] = closes = closes[str(market.since):]
        prices = closes.to_numpy()
        starts = falls(prices)
        figures = [figure for steps in ((STEPS[0],), STEPS) for results in [results_of(prices, starts, steps, None, 250)]
                   for figure in (results.mean(), np.quantile(results, 0.1))]
        print(f'    "{symbol}": Market("{market.name}", {closes.index[0].year}, {count_reached(prices, starts)}, '
              f"{', '.join(f'{figure:.1f}' for figure in figures)}),")
    found = compare_markets(pd.DataFrame(series)["1988":])
    years = found.groupby(found.index.year).mean()
    print(f"Next 250 sessions: two most fallen markets {found.fallen.mean():+.1f}%, two closest to their high "
          f"{found.near_high.mean():+.1f}%; fallen ones better in {(years.fallen > years.near_high).sum()} of {len(years)} years")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--symbol", default=STOCKS)
    parser.add_argument("--since", default="1950", help="first year")
    parser.add_argument("--all", action="store_true", help="every market of the dashboard")
    args = parser.parse_args()
    if args.all:
        return measure_all()
    closes = index_closes(args.symbol, "max")
    if closes is None:
        print("No prices available", file=sys.stderr)
        return 1
    closes = closes[args.since:]
    prices = closes.to_numpy()
    starts = falls(prices)
    print(f"{args.symbol}: {len(starts)} falls of {STEPS[0]}% from {closes.index[0]:%Y-%m-%d} to {closes.index[-1]:%Y-%m-%d}")
    for step, deeper in zip(STEPS[1:], count_reached(prices, starts)[1:], strict=True):
        print(f"  {deeper} of them went on to {step}%")
    ways = {
        "all at the first step": ((STEPS[0],), None),
        "steps": (STEPS, None),
        f"steps, rest after {DEADLINE_SESSIONS}": (STEPS, DEADLINE_SESSIONS),
        "wait for 20%": ((20,), None),
    }
    for sessions in (250, 500):
        for name, (steps, deadline) in ways.items():
            results = results_of(prices, starts, steps, deadline, sessions)
            print(f"{sessions} sessions, {name:22}: n={len(results)}, gain {(results > 0).mean():.0%}, average {results.mean():+.1f}%, "
                  f"worst tenth below {np.quantile(results, 0.1):+.1f}%, worst {results.min():+.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
