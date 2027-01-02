"""How cheap a stock is compared with its own past, and whether that predicts anything.

All signals come from daily closes alone, so they exist for every stock on every
day. Predictions learn from news and have few samples; a panel of stocks and days
has hundreds of thousands. ``scripts/evaluate_price_signals.py`` prints the results.
"""
import math
from typing import NamedTuple

import numpy as np
import pandas as pd

from src.services.horizon_outcomes import HORIZON_SESSIONS

YEAR = 252  # trading sessions
MONTH = 21
VOLATILITY_DECAY = 0.97  # as in FeatureEngineer

# Stocks a day needs for a meaningful ranking
MIN_STOCKS = 20

# The features the predictions already use, and those that look further back
KNOWN_SIGNALS = ("volatility", "momentum_5d", "momentum_20d")
HISTORY_SIGNALS = ("high_1y", "high_3y", "zscore_3y", "momentum_12_1", "reversal_3y")
SIGNALS = KNOWN_SIGNALS + HISTORY_SIGNALS


class SignalQuality(NamedTuple):
    """Mean daily rank correlation with the later return, and how certain it is."""
    ic: float
    t_value: float
    periods: int


def compute_signals(closes: pd.Series) -> pd.DataFrame:
    """Signals of one stock for every session, from that close and earlier ones.

    ``high_1y`` and ``high_3y`` are the close divided by the highest one (1.0 = at
    the high). ``zscore_3y`` is the distance of the log price from its three-year
    mean in standard deviations; below zero is cheap compared with the past.
    ``reversal_3y`` is the return from three years to one year ago. Signals
    without enough history are NaN.
    """
    log_price = np.log(closes)
    volatility = (closes.pct_change() ** 2).ewm(
        alpha=1 - VOLATILITY_DECAY, min_periods=MONTH).mean() ** 0.5
    volatility = volatility.where(volatility > 0)
    window = log_price.rolling(3 * YEAR)
    deviation = window.std()
    return pd.DataFrame({
        "volatility": volatility,
        "momentum_5d": closes.pct_change(5) / (volatility * math.sqrt(5)),
        "momentum_20d": closes.pct_change(20) / (volatility * math.sqrt(20)),
        "high_1y": closes / closes.rolling(YEAR).max(),
        "high_3y": closes / closes.rolling(3 * YEAR).max(),
        "zscore_3y": (log_price - window.mean()) / deviation.where(deviation > 0),
        "momentum_12_1": closes.shift(MONTH) / closes.shift(YEAR) - 1,
        "reversal_3y": closes.shift(YEAR) / closes.shift(3 * YEAR) - 1,
    })


def forward_returns(closes: pd.Series) -> pd.DataFrame:
    """Return per horizon, bought at the close after the signal; NaN while it is open."""
    entry = closes.shift(-1)
    return pd.DataFrame({
        horizon: closes.shift(-1 - sessions) / entry - 1
        for horizon, sessions in HORIZON_SESSIONS.items()
    })


def most_traded(turnover: dict[str, pd.Series], count: int) -> pd.DataFrame:
    """Whether a stock was among the ``count`` most traded ones, by day and symbol.

    Measured by the usual daily turnover of the year before. A list of the companies
    that are large today holds the winners; this one also holds those that were
    large then and fell, as long as they are still listed.
    """
    usual = pd.DataFrame(turnover).sort_index().rolling(YEAR, min_periods=YEAR // 2).median()
    return usual.rank(axis=1, ascending=False) <= count


def build_panel(
    closes_by_symbol: dict[str, pd.Series], extra: dict[str, pd.DataFrame] | None = None,
    members: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Signals and later returns of all stocks, indexed by (date, symbol).

    Record each return's actual exit session before filtering the panel. Days
    with fewer than MIN_STOCKS stocks are left out, such as holidays of the
    largest exchange. ``extra`` adds further signals by symbol, with the same dates.
    ``members`` limits every day to some of the stocks, see :func:`most_traded`.
    """
    extra = extra or {}
    frames = {}
    for symbol, closes in closes_by_symbol.items():
        dates = closes.index.to_series()
        trade_dates = pd.DataFrame({
            f"exit_{horizon}": dates.shift(-1 - sessions)
            for horizon, sessions in HORIZON_SESSIONS.items()
        })
        trade_dates["entry_date"] = dates.shift(-1)
        frames[symbol] = pd.concat([
            compute_signals(closes), forward_returns(closes).add_prefix("return_"),
            trade_dates, extra.get(symbol),
        ], axis=1)
    if members is not None:
        frames = {symbol: frame[members[symbol].reindex(frame.index, fill_value=False)]
                  for symbol, frame in frames.items()}
    panel = pd.concat(frames, names=["symbol", "date"]).swaplevel().sort_index()
    sizes = panel.groupby(level="date")["volatility"].transform("count")
    return panel[sizes >= MIN_STOCKS]


def daily_ranks(frame: pd.DataFrame) -> pd.DataFrame:
    """Rank within each day, from 0 to 1. Removes the market's move and outliers."""
    return frame.groupby(level="date").rank(pct=True)


def rank_ic(score: pd.Series, outcome: pd.Series) -> pd.Series:
    """Spearman correlation between a score and the later return, per day."""
    pair = pd.DataFrame({"score": score, "outcome": outcome}).dropna()
    sizes = pair.groupby(level="date")["score"].transform("size")
    ranks = daily_ranks(pair[sizes >= MIN_STOCKS])
    if ranks.empty:
        return pd.Series(dtype=float)
    ranks -= ranks.groupby(level="date").transform("mean")
    sums = pd.DataFrame({
        "both": ranks["score"] * ranks["outcome"],
        "score": ranks["score"] ** 2,
        "outcome": ranks["outcome"] ** 2,
    }).groupby(level="date").sum()
    spread = (sums["score"] * sums["outcome"]) ** 0.5
    return (sums["both"] / spread.where(spread > 1e-9)).dropna()


def without_own_mean(outcome: pd.Series) -> pd.Series:
    """Returns less the average of the same stock over the whole period.

    A list of today's large companies was chosen with hindsight: those that rose
    for years are in it, and they were near their high all along. That alone gives
    momentum a good score. This correction removes it, and a little too much.
    """
    return outcome - outcome.groupby(level="symbol").transform("mean")


def quality(daily_ic: pd.Series, sessions: int) -> SignalQuality | None:
    """Summary of the daily correlations; None with too few independent periods.

    Returns over 20 sessions overlap from one day to the next. The mean uses every
    day, the uncertainty counts only one period per ``sessions`` days.
    """
    periods = len(daily_ic) // sessions
    if periods < 12:
        return None
    # Averages of consecutive blocks are nearly independent of each other
    blocks = daily_ic.iloc[-periods * sessions:].to_numpy().reshape(periods, sessions).mean(axis=1)
    error = blocks.std(ddof=1) / math.sqrt(periods)
    return SignalQuality(float(blocks.mean()), float(blocks.mean() / error) if error > 0 else 0.0, periods)


def walk_forward_scores(panel: pd.DataFrame, signals: list[str], horizon: str,
                        min_train_years: int = 3) -> pd.Series:
    """Out-of-sample scores of a model trained on all earlier years.

    It learns the rank of the return within the day. Samples whose outcome was
    still open when the test year began are left out of the training.
    """
    from xgboost import XGBRegressor

    sessions = HORIZON_SESSIONS[horizon]
    outcome = f"return_{horizon}"
    features = daily_ranks(panel[signals])
    usable = features.notna().any(axis=1)
    features = features[usable]
    outcomes = panel.loc[usable, [outcome, f"exit_{horizon}"]]
    dates = features.index.get_level_values("date")
    days = dates.unique().sort_values()

    scores = []
    for year in sorted(set(days.year))[min_train_years:]:
        # A stock with missing bars can exit later than its peers.
        eligible = outcomes[outcome].notna() & outcomes[f"exit_{horizon}"].lt(pd.Timestamp(year, 1, 1))
        if not eligible.any():
            continue
        # Neighbouring days share most of their outcome, so a part of them is enough
        train_days = dates[eligible.to_numpy()].unique().sort_values()[::-min(sessions, 5)]
        train = eligible & dates.isin(train_days)
        target = daily_ranks(outcomes.loc[train, [outcome]])[outcome]
        test = dates.year == year
        model = XGBRegressor(
            n_estimators=200, max_depth=3, learning_rate=0.03, subsample=0.5,
            colsample_bytree=0.7, min_child_weight=500, random_state=42, n_jobs=4,
        )
        model.fit(features[train], target)
        scores.append(pd.Series(model.predict(features[test]), index=features.index[test]))
    return pd.concat(scores) if scores else pd.Series(index=features.index[:0], dtype=float)
