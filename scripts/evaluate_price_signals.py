#!/usr/bin/env python3
"""Check whether "cheap compared with the past" predicts returns, and list cheap stocks.

Needs no database and no tokens, only daily prices from Yahoo and, if asked for,
the reports of US companies from SEC EDGAR.

    python scripts/evaluate_price_signals.py              quality of every signal
    python scripts/evaluate_price_signals.py --model      also compare models with and without them
    python scripts/evaluate_price_signals.py --universe 2500 --model   many more stocks
    python scripts/evaluate_price_signals.py --cheap 20   stocks far below their own past
    python scripts/evaluate_price_signals.py --fundamentals --model    value and quality as well
"""
import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

from src.ml.fundamental_signals import FUNDAMENTAL_SIGNALS, compute_fundamental_signals
from src.ml.price_signals import (
    KNOWN_SIGNALS,
    SIGNALS,
    YEAR,
    build_panel,
    compute_signals,
    most_traded,
    quality,
    rank_ic,
    walk_forward_scores,
    without_own_mean,
)
from src.services.horizon_outcomes import HORIZON_SESSIONS
from src.services.market_data import market_data
from src.services.sec_edgar import DEFAULT_USER_AGENT, EdgarClient, EdgarRefusedError

PERIOD = "10y"
COLUMNS = ["Close", "Volume", "Dividends", "Stock Splits"]
PRICE_CACHE = PROJECT_ROOT / "logs" / "prices"
PRICE_CACHE_SECONDS = 3 * 24 * 3600
DOWNLOAD_PART = 100
# Yahoo blocks the whole address after about 1300 histories in a row, and with it
# the running application
DOWNLOAD_PAUSE = 25
PARTS_WITHOUT_PAUSE = 3
# 24 combinations of signal and horizon or more are tried, so chance alone passes t = 2
MIN_T_VALUE = 3.0
# What has to be left without the advantage of stocks chosen with hindsight
MIN_CORRECTED_T_VALUE = 2.0
MODEL_WORKERS = 3  # each trains with four threads


def default_symbols() -> list[str]:
    """Symbols of the large companies the project knows, without cryptocurrencies."""
    logos = json.loads((PROJECT_ROOT / "config" / "company_logos.json").read_text(encoding="utf-8"))["logos"]
    symbols = {logo["symbols"][0] for logo in logos.values() if logo.get("symbols")}
    return sorted(symbol for symbol in symbols if not symbol.endswith("-USD"))


def is_us(symbol: str) -> bool:
    """Whether a symbol trades in the US. Other exchanges close at other times and on other days."""
    return "." not in symbol or symbol.endswith((".A", ".B"))


def load_bars(symbols: list[str]) -> dict[str, pd.DataFrame]:
    """Daily bars, adjusted for splits and dividends, by the exchange's own date.

    They are kept on disk for three days: ten years of 2500 stocks take many minutes
    to download. When Yahoo refuses, the next call continues where this one stopped.
    """
    PRICE_CACHE.mkdir(parents=True, exist_ok=True)
    if any(not re.fullmatch(r"[A-Za-z0-9.^=_-]{1,50}", symbol) for symbol in symbols):
        raise ValueError("Provide valid Yahoo symbols.")
    loaded, missing = {}, []
    for symbol in symbols:
        path = PRICE_CACHE / f"{symbol}.csv"
        try:
            if time.time() - path.stat().st_mtime < PRICE_CACHE_SECONDS:
                cached = pd.read_csv(path, index_col="Date", parse_dates=["Date"], dtype=dict.fromkeys(COLUMNS, float))
                if isinstance(cached.index, pd.DatetimeIndex) and not cached.index.hasnans and list(cached) == COLUMNS:
                    cached.index = cached.index.as_unit("ns")
                    loaded[symbol] = cached
                    continue
        except (OSError, ValueError):
            pass
        missing.append(symbol)
    # In parts, because the price cache holds a limited number of histories
    for start in range(0, len(missing), DOWNLOAD_PART):
        if start >= PARTS_WITHOUT_PAUSE * DOWNLOAD_PART:
            time.sleep(DOWNLOAD_PAUSE)
        part = missing[start:start + DOWNLOAD_PART]
        market_data.warm_up(part, period=PERIOD, quotes=False)
        received = 0
        for symbol in part:
            bars = market_data.get_historical_data(symbol, period=PERIOD)
            received += bars is not None
            if bars is None:
                continue
            bars.index = bars.index.tz_localize(None).normalize().as_unit("ns")
            # The last bar may still be moving
            bars = bars[bars["Close"] > 0].iloc[:-1][COLUMNS]
            loaded[symbol] = bars[~bars.index.duplicated()]
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=PRICE_CACHE, delete=False) as file:
                temporary = Path(file.name)
                try:
                    loaded[symbol].to_csv(file, index_label="Date")
                    file.close()
                    temporary.replace(PRICE_CACHE / f"{symbol}.csv")
                finally:
                    temporary.unlink(missing_ok=True)
        if len(part) >= 20 and received < len(part) / 2:
            print(f"Yahoo refuses more prices. Going on with {len(loaded)} of {len(symbols)} stocks; "
                  "run this again in an hour for the others.")
            break
    # Young listings are stored as well, otherwise every call would ask for them again
    return {symbol: bars for symbol, bars in loaded.items() if len(bars) >= YEAR}


def load_fundamentals(bars: dict[str, pd.DataFrame], client: EdgarClient) -> dict[str, pd.DataFrame]:
    """Value and quality signals of every company the SEC has reports of."""
    signals = {}
    for symbol, history in bars.items():
        facts = client.company_facts(symbol)
        if facts and "us-gaap" in facts:
            signals[symbol] = compute_fundamental_signals(facts, history)
    return signals


def describe(daily_ic: pd.Series, corrected_ic: pd.Series, sessions: int) -> str:
    """Mean, certainty, certainty without hindsight and both halves of the period."""
    result, corrected = quality(daily_ic, sessions), quality(corrected_ic, sessions)
    if result is None or corrected is None:
        return "too little history"
    half = len(daily_ic) // 2
    early, late = daily_ic.iloc[:half].mean(), daily_ic.iloc[half:].mean()
    stable = (abs(result.t_value) >= MIN_T_VALUE and early * late > 0
              and corrected.t_value * (1 if result.ic > 0 else -1) >= MIN_CORRECTED_T_VALUE)
    return (f"{result.ic:>+7.3f} {result.t_value:>+6.1f} {corrected.t_value:>+7.1f} {early:>+7.3f} {late:>+7.3f} "
            f"{result.periods:>8}  {'holds' if stable else 'not proven'}")


HEADER = f"{'IC':>7} {'t':>6} {'t corr.':>7} {'1st':>7} {'2nd':>7} {'periods':>8}"


def show_signals(panel: pd.DataFrame, signals: tuple[str, ...]) -> None:
    for horizon, sessions in HORIZON_SESSIONS.items():
        print(f"\n{horizon:<16}{HEADER}")
        outcome = panel[f"return_{horizon}"]
        corrected = without_own_mean(outcome)
        for signal in signals:
            score = panel[signal]
            print(f"{signal:<16}{describe(rank_ic(score, outcome), rank_ic(score, corrected), sessions)}")


def show_models(panel: pd.DataFrame, old: tuple[str, ...], new: tuple[str, ...]) -> None:
    """Compare a model that knows the signals ``old`` with one that knows ``old`` and ``new``."""
    more = old + new
    print("\nModel trained on earlier years only, scored on the next one")
    jobs = [(signals, horizon) for horizon in HORIZON_SESSIONS for signals in (old, more)]
    with ThreadPoolExecutor(MODEL_WORKERS) as pool:
        scores = dict(zip(jobs, pool.map(
            lambda job: walk_forward_scores(panel, list(job[0]), job[1]), jobs), strict=True))
    for horizon, sessions in HORIZON_SESSIONS.items():
        print(f"\n{horizon:<16}{HEADER}")
        outcome = panel[f"return_{horizon}"]
        outcomes = (outcome, without_own_mean(outcome))
        known = [rank_ic(scores[old, horizon], result) for result in outcomes]
        both = [rank_ic(scores[more, horizon], result) for result in outcomes]
        gain = [(after - before).dropna() for after, before in zip(both, known, strict=True)]
        for name, values in (("before", known), ("with new signals", both), ("difference", gain)):
            print(f"{name:<16}{describe(*values, sessions)}")


def show_cheap(closes: dict[str, pd.Series], count: int) -> None:
    latest = pd.DataFrame({symbol: compute_signals(series).iloc[-1] for symbol, series in closes.items()}).T
    cheapest = latest.dropna(subset=["zscore_3y"]).sort_values("zscore_3y").head(count)
    print(f"\n{'Symbol':<10}{'z 3y':>7}{'below 1y high':>15}{'below 3y high':>15}{'12-1 mom.':>11}{'20d':>7}")
    for symbol, row in cheapest.iterrows():
        print(f"{symbol:<10}{row.zscore_3y:>+7.1f}{1 - row.high_1y:>15.0%}{1 - row.high_3y:>15.0%}"
              f"{row.momentum_12_1:>+11.0%}{row.momentum_20d:>+7.1f}")
    print("\nFar below its own past is not the same as undervalued: profits may have fallen too.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--symbols", nargs="+", help="Yahoo symbols (default: the known large "
                                                     "companies, for the quality only those in the US)")
    parser.add_argument("--universe", type=int, metavar="N",
                        help="load the N largest companies from the list of the SEC, and compare "
                             "on every day those that were traded most at that time")
    parser.add_argument("--daily-stocks", type=int, default=500, metavar="N",
                        help="stocks per day with --universe (default: 500)")
    parser.add_argument("--model", action="store_true", help="compare models with and without the signals")
    parser.add_argument("--cheap", type=int, metavar="N", help="list the N cheapest stocks instead")
    parser.add_argument("--fundamentals", action="store_true",
                        help="add value and quality from the reports at the SEC (US companies)")
    parser.add_argument("--sec-user-agent", default=DEFAULT_USER_AGENT, metavar="TEXT",
                        help="how to introduce yourself to the SEC; sent with every request to it")
    args = parser.parse_args()
    try:
        run(args)
    except EdgarRefusedError as error:
        raise SystemExit(f"{error}. It may want a contact address: --sec-user-agent "
                         "\"name address\"") from error


def run(args: argparse.Namespace) -> None:
    client = EdgarClient(args.sec_user_agent)

    symbols = args.symbols or (client.largest_companies(args.universe) if args.universe else default_symbols())
    if not args.symbols and not args.cheap:
        symbols = [symbol for symbol in symbols if is_us(symbol)]
    bars = load_bars(symbols)
    closes = {symbol: history["Close"] for symbol, history in bars.items()}
    if not closes:
        raise SystemExit("No price history could be loaded.")
    if args.cheap:
        show_cheap(closes, args.cheap)
        return

    fundamentals = load_fundamentals(bars, client) if args.fundamentals else {}
    if args.fundamentals and not fundamentals:
        raise SystemExit("The SEC has no reports of these companies.")
    members = None
    if args.universe:
        members = most_traded({symbol: history["Close"] * history["Volume"]
                               for symbol, history in bars.items()}, args.daily_stocks)
    panel = build_panel(closes, fundamentals, members)
    if panel.empty:
        raise SystemExit("Too few stocks for a ranking.")
    dates = panel.index.get_level_values("date")
    print(f"{len(closes)} stocks, {len(panel)} samples, {dates.min():%Y-%m-%d} to {dates.max():%Y-%m-%d}")
    if fundamentals:
        print(f"Reports of {len(fundamentals)} companies")
    show_signals(panel, SIGNALS + (FUNDAMENTAL_SIGNALS if fundamentals else ()))
    if args.model and fundamentals:
        show_models(panel, SIGNALS, FUNDAMENTAL_SIGNALS)
    elif args.model:
        show_models(panel, KNOWN_SIGNALS, tuple(s for s in SIGNALS if s not in KNOWN_SIGNALS))
    print("\nIC is the rank correlation with the later return; 0.02 to 0.05 is already good. "
          "Costs are not included.")
    if args.universe:
        print("Companies that are no longer listed are missing.")
    else:
        print("The list holds today's large companies, chosen with hindsight: past winners are in it, "
              "failed ones are missing.")
    print("'t corr.' removes the average return of each "
          "stock. Only what stays clear in both is marked 'holds'.")


if __name__ == "__main__":
    main()
