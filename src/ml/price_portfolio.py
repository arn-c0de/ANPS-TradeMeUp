"""Cost sensitivity of matched, long-only portfolios from walk-forward scores."""

import numpy as np
import pandas as pd

from src.ml.price_signals import MIN_STOCKS
from src.services.horizon_outcomes import HORIZON_SESSIONS

LONG_FRACTION = 0.20


def _top_weights(scores: pd.Series) -> pd.Series:
    """Equal slots for the top fifth, sharing cutoff slots among ties."""
    slots = max(1, int(len(scores) * LONG_FRACTION))
    chosen = scores.nlargest(slots, keep="all")
    cutoff = chosen.eq(chosen.iloc[-1])
    weights = pd.Series(1 / slots, index=chosen.index)
    weights.loc[cutoff] = (slots - (~cutoff).sum()) / (slots * cutoff.sum())
    return weights


def ranked_windows(
    scores: pd.DataFrame, panel: pd.DataFrame, market_days: pd.DatetimeIndex, horizon: str,
) -> tuple[pd.DataFrame, int]:
    """Gross returns and turnover by window, with the same schedule for both models.

    Choose holdings from scores before checking fills. An unpriced selection in
    either model drops the entire window. Price gaps break holdings continuity.
    """
    available = scores.where(np.isfinite(scores)).dropna()
    if available.empty:
        return pd.DataFrame(), 0
    hold = HORIZON_SESSIONS[horizon]
    outcome, exit_column = f"return_{horizon}", f"exit_{horizon}"
    first = market_days.searchsorted(available.index.get_level_values("date").min())
    schedule = range(first, len(market_days) - hold - 1, hold)
    by_day = {day: rows.droplevel("date") for day, rows in available.groupby(level="date")}
    previous = None
    rows = []
    for offset in schedule:
        signal, entry, exit_ = market_days[[offset, offset + 1, offset + 1 + hold]]
        daily = by_day.get(signal)
        if daily is not None and len(daily) >= MIN_STOCKS:
            weights = pd.DataFrame({name: _top_weights(daily[name]) for name in daily}).fillna(0.0)
            selected = panel.xs(signal, level="date").reindex(weights.index)
            moves = selected[outcome]
            priced = np.isfinite(moves) & selected["entry_date"].eq(entry) & selected[exit_column].eq(exit_)
            if priced.all():
                gross = weights.mul(moves, axis=0).sum()
                turnover = weights.sum() if previous is None else weights.subtract(previous, fill_value=0.0).abs().sum()
                rows.append((signal, gross, turnover, False))
                previous = weights.mul(1 + moves, axis=0).div((1 + gross).where(gross > -1)).fillna(0.0)
                continue
        if previous is not None:
            signal_day, gross, turnover, _ = rows[-1]
            rows[-1] = signal_day, gross, turnover, True
            previous = None
    if previous is not None:
        signal_day, gross, turnover, _ = rows[-1]
        rows[-1] = signal_day, gross, turnover, True
    if not rows:
        return pd.DataFrame(), len(schedule)

    dates, gross, turnover, liquidation = zip(*rows, strict=True)
    index = pd.DatetimeIndex(dates, name="date")
    return pd.concat({
        "gross": pd.DataFrame(list(gross), index=index),
        "turnover": pd.DataFrame(list(turnover), index=index),
        "liquidation": pd.Series(liquidation, index=index).to_frame("close"),
    }, axis=1), len(schedule)


def net_window_returns(windows: pd.DataFrame, cost_bps: float) -> pd.DataFrame:
    """Apply half the round-trip cost per dollar bought or sold."""
    one_way = cost_bps / 20_000
    after_entry = (1 - one_way * windows["turnover"]) * (1 + windows["gross"])
    return after_entry.mul(1 - one_way * windows["liquidation"]["close"], axis=0) - 1
