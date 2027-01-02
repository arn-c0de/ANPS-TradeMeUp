#!/usr/bin/env python3
"""Check whether "cheap compared with the past" predicts returns, and list cheap stocks.

Needs no database and no tokens, only daily prices from Yahoo and, if asked for,
the reports of US companies from SEC EDGAR.

    python scripts/evaluate_price_signals.py              quality of every signal
    python scripts/evaluate_price_signals.py --model      also compare models with and without them
    python scripts/evaluate_price_signals.py --universe 2500 --model   many more stocks
    python scripts/evaluate_price_signals.py --cheap 20   stocks far below their own past
    python scripts/evaluate_price_signals.py --fundamentals --model    value and quality as well
    python scripts/evaluate_price_signals.py --cash-flow --model       test trailing free cash flow yield
    python scripts/evaluate_price_signals.py --cash-flow --model --costs   compare portfolios after costs
    python scripts/evaluate_price_signals.py --candidate momentum_12_1 --model --costs
"""
import argparse
import json
import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from src.ml.fundamental_signals import (
    FREE_CASH_FLOW_YIELD,
    FUNDAMENTAL_SIGNALS,
    compute_free_cash_flow_yield,
    compute_fundamental_signals,
)
from src.ml.price_portfolio import net_window_returns, ranked_windows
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
from src.strategies.statistics import BASIS_POINTS, MIN_DAYS, MIN_PERIODS, interval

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
MIN_MODEL_IC_GAIN = 0.005
MODEL_WORKERS = 3  # each trains with four threads
PORTFOLIO_COSTS_BPS = (10, 25)
PRICE_CANDIDATES = tuple(signal for signal in SIGNALS if signal not in KNOWN_SIGNALS)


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


def load_fundamentals(
    bars: dict[str, pd.DataFrame], client: EdgarClient, *, cash_flow: bool = False,
) -> dict[str, pd.DataFrame]:
    """Value and quality signals of every company the SEC has reports of."""
    signals = {}
    for symbol, history in bars.items():
        facts = client.company_facts(symbol)
        if facts and "us-gaap" in facts:
            signals[symbol] = compute_fundamental_signals(facts, history)
            if cash_flow:
                signals[symbol][FREE_CASH_FLOW_YIELD] = compute_free_cash_flow_yield(facts, history)
    return signals


def describe(daily_ic: pd.Series, corrected_ic: pd.Series, sessions: int, *, model_gain: bool = False) -> str:
    """Mean, certainty, certainty without hindsight and both halves of the period."""
    result, corrected = quality(daily_ic, sessions), quality(corrected_ic, sessions)
    if result is None or corrected is None:
        return "too little history"
    half = len(daily_ic) // 2
    early, late = daily_ic.iloc[:half].mean(), daily_ic.iloc[half:].mean()
    if model_gain:
        if result.ic < MIN_MODEL_IC_GAIN:
            verdict = f"below +{MIN_MODEL_IC_GAIN:.3f} IC gate"
        elif min(early, late) <= 0 or result.t_value < MIN_T_VALUE or corrected.t_value < MIN_CORRECTED_T_VALUE:
            verdict = "gain not established"
        else:
            verdict = "passes IC checks before costs"
    else:
        stable = (abs(result.t_value) >= MIN_T_VALUE and early * late > 0
                  and corrected.t_value * (1 if result.ic > 0 else -1) >= MIN_CORRECTED_T_VALUE)
        verdict = "holds" if stable else "not proven"
    return (f"{result.ic:>+7.3f} {result.t_value:>+6.1f} {corrected.t_value:>+7.1f} {early:>+7.3f} {late:>+7.3f} "
            f"{result.periods:>8}  {verdict}")


HEADER = f"{'IC':>7} {'t':>6} {'t corr.':>7} {'1st':>7} {'2nd':>7} {'periods':>8}"
LABEL_WIDTH = max(17, len(FREE_CASH_FLOW_YIELD) + 1)


def show_signals(panel: pd.DataFrame, signals: tuple[str, ...]) -> None:
    for horizon, sessions in HORIZON_SESSIONS.items():
        print(f"\n{horizon:<{LABEL_WIDTH}}{HEADER}")
        outcome = panel[f"return_{horizon}"]
        corrected = without_own_mean(outcome)
        for signal in signals:
            score = panel[signal]
            print(f"{signal:<{LABEL_WIDTH}}{describe(rank_ic(score, outcome), rank_ic(score, corrected), sessions)}")


def cost_interval(differences: np.ndarray, block: int, tests: int) -> str:
    if len(differences) < max(MIN_DAYS, MIN_PERIODS * block):
        return "too few windows for an interval"
    _, low, high = interval(differences, np.ones(len(differences)), block, tests)
    return f"adjusted 95% interval [{low:+.1f}, {high:+.1f}]"


def show_portfolio_costs(
    paired: pd.DataFrame, panel: pd.DataFrame, market_days: pd.DatetimeIndex, horizon: str,
) -> None:
    windows, planned = ranked_windows(paired, panel, market_days, horizon)
    if windows.empty:
        print(f"Portfolio costs  ·  0/{planned} priced windows")
        return
    block = math.ceil(20 / HORIZON_SESSIONS[horizon])
    total_tests = len(PORTFOLIO_COSTS_BPS) * len(HORIZON_SESSIONS)
    print(f"Portfolio costs  ·  {len(windows)}/{planned} priced windows  ·  mean net bps per window")
    for cost in PORTFOLIO_COSTS_BPS:
        net = net_window_returns(windows, cost) * BASIS_POINTS
        before, after = net["before"], net["with new signals"]
        differences = (after - before).to_numpy()
        print(f"  {cost:2d} bps round trip  {before.mean():+7.1f} -> {after.mean():+7.1f}"
              f"  Δ {differences.mean():+6.1f}  {cost_interval(differences, block, total_tests)}")
    show_equal_weight(paired, panel, market_days, horizon, block, total_tests)


def show_equal_weight(
    paired: pd.DataFrame, panel: pd.DataFrame, market_days: pd.DatetimeIndex, horizon: str,
    block: int, total_tests: int,
) -> None:
    # Equal scores share even the cutoff slots, giving each eligible stock equal weight.
    windows, planned = ranked_windows(paired.assign(equal_weight=0.0), panel, market_days, horizon)
    print(f"Equal-weight comparison  ·  {len(windows)}/{planned} priced windows  ·  mean net bps per window")
    if windows.empty:
        return
    for cost in PORTFOLIO_COSTS_BPS:
        net = net_window_returns(windows, cost) * BASIS_POINTS
        benchmark = net["equal_weight"]
        print(f"  {cost:2d} bps round trip  equal-weight {benchmark.mean():+7.1f}")
        for label in ("before", "with new signals"):
            excess = (net[label] - benchmark).to_numpy()
            print(f"    {label:<16} {net[label].mean():+7.1f}  vs equal weight {excess.mean():+6.1f}"
                  f"  {cost_interval(excess, block, 2 * total_tests)}")


def show_models(
    panel: pd.DataFrame, old: tuple[str, ...], new: tuple[str, ...], *,
    market_days: pd.DatetimeIndex | None = None,
) -> None:
    """Compare a model that knows the signals ``old`` with one that knows ``old`` and ``new``."""
    more = old + new
    panel = panel.loc[panel[list(old)].notna().any(axis=1)]
    print("\nModels trained on earlier years only and compared on matching out-of-sample observations")
    jobs = [(signals, horizon) for horizon in HORIZON_SESSIONS for signals in (old, more)]
    with ThreadPoolExecutor(MODEL_WORKERS) as pool:
        scores = dict(zip(jobs, pool.map(
            lambda job: walk_forward_scores(panel, list(job[0]), job[1]), jobs), strict=True))
    for horizon, sessions in HORIZON_SESSIONS.items():
        print(f"\n{horizon:<{LABEL_WIDTH}}{HEADER}")
        outcome = panel[f"return_{horizon}"]
        paired = pd.concat({"before": scores[old, horizon], "with new signals": scores[more, horizon]}, axis=1).dropna()
        correlations = []
        for result in (outcome, without_own_mean(outcome)):
            daily = pd.DataFrame({name: rank_ic(paired[name], result) for name in paired}).dropna()
            daily["difference"] = daily["with new signals"] - daily["before"]
            correlations.append(daily)
        raw, corrected = correlations
        for name in raw:
            line = describe(raw[name], corrected[name], sessions, model_gain=name == "difference")
            print(f"{name:<{LABEL_WIDTH}}{line}")
        if market_days is not None:
            show_portfolio_costs(paired, panel, market_days, horizon)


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
    parser.add_argument("--costs", action="store_true", help="also test ranked portfolios at 10 and 25 bps round trip")
    parser.add_argument("--cheap", type=int, metavar="N", help="list the N cheapest stocks instead")
    parser.add_argument("--fundamentals", action="store_true",
                        help="add value and quality from the reports at the SEC (US companies)")
    parser.add_argument("--cash-flow", action="store_true",
                        help="test trailing free cash flow yield from SEC filings")
    parser.add_argument("--candidate", choices=PRICE_CANDIDATES,
                        help="isolate one price signal; with --model, add it to the known price signals")
    parser.add_argument("--sec-user-agent", default=DEFAULT_USER_AGENT, metavar="TEXT",
                        help="how to introduce yourself to the SEC; sent with every request to it")
    args = parser.parse_args()
    if args.costs and (not args.model or args.cheap):
        parser.error("--costs requires --model and cannot be combined with --cheap")
    if args.candidate and (args.cheap or args.cash_flow or args.fundamentals):
        parser.error("--candidate cannot be combined with --cheap, --cash-flow or --fundamentals")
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

    use_reports = args.fundamentals or args.cash_flow
    fundamentals = load_fundamentals(bars, client, cash_flow=args.cash_flow) if use_reports else {}
    if use_reports and not fundamentals:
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
    market_days = pd.DatetimeIndex(sorted(set().union(*(prices.index for prices in closes.values())))) if args.costs else None
    candidate = FREE_CASH_FLOW_YIELD if args.cash_flow else args.candidate
    if candidate:
        covered = panel.dropna(subset=[candidate])
        label = "Free cash flow yield" if args.cash_flow else candidate
        print(f"{label} available for {len(covered):,} of {len(panel):,} samples "
              f"across {covered.index.get_level_values('symbol').nunique()} stocks")
        if covered.empty:
            raise SystemExit(f"No usable history for {candidate}.")
        show_signals(covered, (candidate,))
        if args.model:
            baseline = SIGNALS + FUNDAMENTAL_SIGNALS if args.cash_flow else KNOWN_SIGNALS
            show_models(covered, baseline, (candidate,), market_days=market_days)
    else:
        show_signals(panel, SIGNALS + (FUNDAMENTAL_SIGNALS if fundamentals else ()))
        if args.model and fundamentals:
            show_models(panel, SIGNALS, FUNDAMENTAL_SIGNALS, market_days=market_days)
        elif args.model:
            show_models(panel, KNOWN_SIGNALS, PRICE_CANDIDATES, market_days=market_days)
    print("\nIC is the rank correlation with the later return; 0.02 to 0.05 is already good. "
          "The IC tables use gross returns.")
    if args.universe:
        print("Companies that are no longer listed are missing.")
    else:
        print("The list holds today's large companies, chosen with hindsight: past winners are in it, "
              "failed ones are missing.")
    print("'t corr.' removes the average return of each "
          "stock. Only what stays clear in both is marked 'holds'.")


if __name__ == "__main__":
    main()
