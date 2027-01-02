#!/usr/bin/env python3
"""What US stocks did after past market shocks, as the emergency mode defines them.

Shows whether selling in a shock would have helped. Needs no database. Copy new
results to PAST_* in src/services/portfolio_crisis.py.
"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.market_crisis import (  # noqa: E402
    SESSIONS,
    SHOCK_FALL,
    SHOCK_VIX,
    STOCKS,
    VOLATILITY,
    index_closes,
)

QUIET_SESSIONS = 20  # without a shock before a new one counts


def shock_starts(stocks: pd.Series, vix: pd.Series) -> pd.Series:
    """True on the first day of each shock."""
    shock = (vix >= SHOCK_VIX) & (stocks.pct_change(SESSIONS) * 100 <= SHOCK_FALL)
    return shock & ~shock.shift(1, fill_value=False).rolling(QUIET_SESSIONS, min_periods=1).max().astype(bool)


def main() -> int:
    stocks, vix = index_closes(STOCKS, "max"), index_closes(VOLATILITY, "max")
    if stocks is None or vix is None:
        print("No prices available", file=sys.stderr)
        return 1
    prices = pd.DataFrame({"stocks": stocks, "vix": vix}).dropna()
    starts = shock_starts(prices.stocks, prices.vix)
    print(f"{starts.sum()} shocks from {prices.index[0]:%Y-%m-%d} to {prices.index[-1]:%Y-%m-%d} "
          f"(VIX at least {SHOCK_VIX:g}, {SHOCK_FALL:g}% in {SESSIONS} sessions)")
    for sessions in (5, 20, 60):
        later = (prices.stocks.shift(-sessions) / prices.stocks - 1) * 100
        for name, values in (("after a shock", later[starts].dropna()), ("any day", later.dropna())):
            print(f"{sessions:3} sessions, {name:13}: higher {(values > 0).mean():.0%}, "
                  f"average {values.mean():+.1f}%, worst tenth below {values.quantile(0.1):+.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
