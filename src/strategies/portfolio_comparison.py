"""Calendar-year comparisons of listed ETFs that implement portfolio strategies."""

from datetime import date

import numpy as np
import pandas as pd

from src.strategies.outlook import sessions

ETF_PAIRS = {
    "sp500_equal_weight": ("RSP", "SPY"),
    "free_cash_flow_yield_growth": ("VFLO", "VONV"),
    "index_deletion_reversal": ("NIXT", "DFAT"),
    "profitable_small_cap_value": ("AVUV", "IWN"),
}


def year_bounds(year: int) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Last New York session of the previous year and of the requested year."""
    previous = sessions(date(year - 1, 12, 20), date(year - 1, 12, 31))
    current = sessions(date(year, 12, 20), date(year, 12, 31))
    return previous[-1], current[-1]


def compare_etfs(bars: dict[str, pd.DataFrame], year: int) -> dict:
    """Measure USD returns and closing drawdowns from dividend-adjusted closes."""
    start, end = year_bounds(year)
    # Use observed sessions across all funds so that full-market closures do not count as gaps.
    closes = pd.DataFrame(
        {symbol: frame["Close"].sort_index().loc[start:end] for symbol, frame in bars.items()},
    )
    dates = closes.index.union(pd.DatetimeIndex([start, end])).sort_values()
    closes = closes.reindex(dates)
    closes = closes.where(np.isfinite(closes) & (closes > 0))

    rows = {}
    for strategy, (fund, benchmark) in ETF_PAIRS.items():
        row = rows[strategy] = {"fund": fund, "benchmark": benchmark}
        prices = closes.reindex(columns=[fund, benchmark])
        missing = [symbol for symbol in prices if prices[symbol].isna().any()]
        if missing:
            row["reason"] = f"Incomplete adjusted close history for {', '.join(missing)}"
            continue
        returns = prices.iloc[-1] / prices.iloc[0] - 1
        drawdowns = (prices / prices.cummax() - 1).min()
        row.update(
            fund_return=float(returns[fund]),
            benchmark_return=float(returns[benchmark]),
            excess_return=float(returns[fund] - returns[benchmark]),
            fund_max_drawdown=float(drawdowns[fund]),
            benchmark_max_drawdown=float(drawdowns[benchmark]),
        )
    return {"year": year, "from": str(start.date()), "to": str(end.date()), "rows": rows}
