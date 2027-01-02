#!/usr/bin/env python3
"""Check whether the buy and reduce signals of the Portfolio tab were worth following.

Rebuilds the signals of every past week from the predictions that existed then, and
compares the return over the next 20 sessions with the average of all securities
that had a signal in the same week. Only reads from the database.

    python scripts/evaluate_portfolio_signals.py --weeks 26
"""
import argparse
import sys
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import mean, stdev

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.horizon_outcomes import forward_return, naive_utc, normalize_daily_bars
from src.services.market_data import market_data, period_covering
from src.services.portfolio_advice import (
    BUY_SCORE,
    REDUCE_SCORE,
    SIGNAL_MAX_AGE_DAYS,
    combine_predictions,
    load_past_predictions,
)

SESSIONS = 20
THRESHOLDS = (0.05, 0.10, 0.15, 0.20, 0.30)
MIN_PEERS = 5  # securities a week needs for a meaningful average
MIN_WEEKS = 12  # the 20-session windows overlap, so these are about 3 independent ones


def observe(predictions: list, bars: dict, weeks: int, now: datetime) -> dict[datetime, list[tuple[float, float]]]:
    """Score and later return in excess of the week's average, in percent, by week."""
    observations = {}
    for week in range(1, weeks + 1):
        as_of = now - timedelta(weeks=week)
        start = as_of - timedelta(days=SIGNAL_MAX_AGE_DAYS)
        signals = combine_predictions((p for p in predictions if start <= p.created_at <= as_of), as_of)
        results = []
        for entity_id, signal in signals.items():
            history = bars.get(entity_id)
            # Without an earlier bar, the history starts late and the entry would be too
            usable = history is not None and naive_utc(as_of) >= history.index[0]
            outcome = forward_return(history, as_of, SESSIONS, now) if usable else None
            if outcome:
                results.append((signal.score, outcome.fraction * 100))
        if len(results) >= MIN_PEERS:
            average = mean(result for _, result in results)
            observations[as_of] = [(score, result - average) for score, result in results]
    return observations


def weekly_excess(observations: dict, threshold: float) -> tuple[list[float], int]:
    """Average excess return of each week's signals beyond a threshold, and their number.

    A positive threshold selects scores above it, a negative one scores below it.
    """
    weeks, count = [], 0
    for results in observations.values():
        chosen = [excess for score, excess in results
                  if (score >= threshold if threshold > 0 else score <= threshold)]
        if chosen:
            weeks.append(mean(chosen))
            count += len(chosen)
    return weeks, count


def verdict(excess: list[float], buy: bool) -> str:
    """Cautious reading of weekly averages."""
    if len(excess) < MIN_WEEKS:
        return "too few weeks"
    # Neighbouring weeks share most of their 20 sessions: count every fourth as independent
    error = stdev(excess) / (len(excess) / 4) ** 0.5
    advantage = mean(excess) if buy else -mean(excess)
    if advantage > 2 * error:
        return "worked"
    return "worked the wrong way" if advantage < -2 * error else "no clear effect"


def readiness(first: datetime, count: int, now: datetime) -> str:
    """When a verdict is possible, from the first prediction and their number."""
    needed = timedelta(weeks=MIN_WEEKS + SESSIONS // 5)  # 20 sessions are four weeks
    if first + needed > now:
        return (f"There is enough history for a verdict from about {first + needed:%Y-%m-%d}, "
                "if the pipeline keeps running.")
    return (f"Only {count} predictions since {first:%Y-%m-%d}: most weeks have too few. If the pipeline runs "
            f"all the time from now on, a verdict is possible from about {now + needed:%Y-%m-%d}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--weeks", type=int, default=26, help="past weeks to check (default: 26)")
    parser.add_argument("--max-tickers", type=int, default=300,
                        help="price histories to load, most predicted securities first (default: 300)")
    args = parser.parse_args()

    now = datetime.now(UTC)
    days = args.weeks * 7 + SIGNAL_MAX_AGE_DAYS
    predictions = load_past_predictions(now - timedelta(days=days))
    counts = defaultdict(int)
    for prediction in predictions:
        counts[prediction.entity_id] += 1
    tickers = sorted(counts, key=counts.get, reverse=True)[:args.max_tickers]
    print(f"{len(predictions)} predictions for {len(counts)} securities; loading {len(tickers)} price histories...")
    period = period_covering(days + 7)
    bars = {}
    # In parts, because the price cache holds a limited number of histories
    for start in range(0, len(tickers), 100):
        part = tickers[start:start + 100]
        market_data.warm_up(part, period=period, quotes=False)
        for ticker in part:
            bars[ticker] = normalize_daily_bars(market_data.get_historical_data(ticker, period=period))

    observations = observe(predictions, bars, args.weeks, now)
    if predictions and len(observations) < MIN_WEEKS:
        print(readiness(predictions[-1].created_at, len(predictions), now))
    if not observations:
        print(f"No week with at least {MIN_PEERS} signals whose {SESSIONS} sessions have ended. "
              "Let the pipeline run for some more weeks and try again.")
        return
    print(f"\nReturn over {SESSIONS} sessions compared with all signals of the same week "
          f"({len(observations)} weeks)\n")
    print(f"{'Score':>10} {'Signals':>8} {'Weeks':>6} {'Excess':>8} {'Weeks >0':>9}  Result")
    for threshold in (*THRESHOLDS, *(-t for t in THRESHOLDS)):
        excess, count = weekly_excess(observations, threshold)
        label = f"{'>=' if threshold > 0 else '<='} {threshold:+.2f}"
        marker = "  (used now)" if threshold in (BUY_SCORE, REDUCE_SCORE) else ""
        if not excess:
            print(f"{label:>10} {0:>8}{marker}")
            continue
        print(f"{label:>10} {count:>8} {len(excess):>6} {mean(excess):>+7.2f}% "
              f"{sum(e > 0 for e in excess) / len(excess):>8.0%}  {verdict(excess, threshold > 0)}{marker}")
    print("\nBuy signals should have a positive excess, reduce signals a negative one. "
          "Trading costs are not included.\nPicking the best of several thresholds makes it look "
          "better than it is; change one only if its neighbours agree.")


if __name__ == "__main__":
    main()
