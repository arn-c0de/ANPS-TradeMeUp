"""Buying weakness: mean reversion, panic, gaps and calm stocks."""
import pandas as pd

from src.strategies.rules.base import SHORTEST_MONTH, long_short, open_rule, price_rule, rank_rule
from src.strategies.rules.trend import both_ends, month_end


def rsi(close: pd.Series, length: int) -> pd.Series:
    change = close.diff()
    gains, losses = (part.clip(lower=0).ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
                     for part in (change, -change))
    return 100 * gains / (gains + losses)


def uptrend(close: pd.Series) -> pd.Series:
    return close > close.rolling(200).mean()


@price_rule("rsi_2_pullback", hold=5)
def rsi_2_pullback(bars):
    """Buys above the 200-day average after an RSI of two days below 10, and holds for five sessions."""
    return long_short(uptrend(bars["Close"]) & (rsi(bars["Close"], 2) < 10))


@price_rule("bollinger_band_reentry", hold=5)
def bollinger_band_reentry(bars):
    """Buys after the first close back inside the lower band (20 days, two deviations), and holds for five sessions."""
    close = bars["Close"]
    middle = close.rolling(20).mean()
    lower = middle - 2 * close.rolling(20).std(ddof=0)
    return long_short((close.shift(1) < lower.shift(1)) & (close >= lower) & (close < middle))


@price_rule("internal_bar_strength", hold=1)
def internal_bar_strength(bars):
    """Buys after a close in the lowest fifth of the day's range and sells short after one in the highest, for one session."""
    size = bars["High"] - bars["Low"]
    strength = (bars["Close"] - bars["Low"]) / size.where(size > 0)
    return long_short(strength <= 0.2, strength >= 0.8)


@price_rule("multiple_down_days", hold=5)
def multiple_down_days(bars):
    """Buys after four lower closes in five days, above the 200-day and below the 5-day average, for five sessions."""
    close = bars["Close"]
    return long_short(((close.diff() < 0).rolling(5).sum() >= 4) & uptrend(close) & (close < close.rolling(5).mean()))


@price_rule("high_volume_panic_reversal", hold=5)
def high_volume_panic_reversal(bars):
    """Buys after a fall of at least 8% on exceptional volume, and holds for five sessions."""
    before = bars["Volume"].shift(1).rolling(250)
    return long_short((bars["Close"].pct_change(fill_method=None) <= -0.08)
                      & (bars["Volume"] >= before.mean() + 2 * before.std()))


@rank_rule("weekly_short_term_reversal", hold=4)  # with 5, a week after a holiday was left out
def weekly_short_term_reversal(closes):
    """Every week buys the fifth of the stocks that fell most in five sessions and sells the best fifth short."""
    week = pd.Series(closes.index.isocalendar().week.to_numpy(), index=closes.index)
    # The next session says whether a week is over; for the newest day it is not known
    last_of_week = (week != week.shift(-1)) & (closes.index != closes.index[-1])
    return -both_ends(closes.pct_change(5, fill_method=None).rank(axis=1, pct=True), 0.2, last_of_week)


@rank_rule("low_volatility_portfolio", hold=SHORTEST_MONTH)
def low_volatility_portfolio(closes):
    """Every month buys the fifth of the stocks with the smallest swings of the last year, in equal parts."""
    rank = closes.pct_change(fill_method=None).rolling(252).std().rank(axis=1, pct=True)
    return (rank <= 0.2).astype(float).where(month_end(closes.index), 0.0)


def _gap(bars: pd.DataFrame) -> pd.Series:
    return bars["Open"] / bars["Close"].shift(1) - 1


@open_rule("opening_gap_fade")
def opening_gap_fade(bars):
    """Trades against an open of at least 0.5% away from the last close but inside the last range, from open to close."""
    gap = _gap(bars)
    return long_short((gap <= -0.005) & (bars["Open"] >= bars["Low"].shift(1)),
                      (gap >= 0.005) & (bars["Open"] <= bars["High"].shift(1)))


@open_rule("gap_and_go")
def gap_and_go(bars):
    """Buys an open more than 4% above the last close and sells at the close of the same day."""
    return long_short(_gap(bars) > 0.04)
