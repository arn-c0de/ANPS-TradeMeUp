"""Trend following, momentum and breakouts on daily prices."""
import pandas as pd

from src.strategies.rules.base import SHORTEST_MONTH, long_short, price_rule, rank_rule, starts

YEAR, MONTH = 252, 21


def true_range(bars: pd.DataFrame) -> pd.Series:
    before = bars["Close"].shift(1)
    return pd.concat([bars["High"] - bars["Low"], (bars["High"] - before).abs(), (bars["Low"] - before).abs()],
                     axis=1).max(axis=1)


def month_end(days: pd.DatetimeIndex) -> pd.Series:
    """The last session of every month: its close decides what is traded at the first open of the next one."""
    month = pd.Series(days.month, index=days)
    # The next session says whether a month is over; for the newest day it is not known
    return (month != month.shift(-1)) & (days != days[-1:].max())


def both_ends(rank: pd.DataFrame, share: float, when: pd.Series) -> pd.DataFrame:
    """1 for the highest ``share`` of each day, -1 for the lowest, only on the days ``when``."""
    return ((rank > 1 - share).astype(float) - (rank <= share).astype(float)).where(when, 0.0)


@price_rule("donchian_turtle_system_2", hold=20)
def donchian_turtle_system_2(bars):
    """Buys after a close above the high of the 55 sessions before, sells short below their low."""
    close = bars["Close"]
    return long_short(starts(close > bars["High"].rolling(55).max().shift(1)),
                      starts(close < bars["Low"].rolling(55).min().shift(1)))


@price_rule("moving_average_crossover_50_200", hold=20)
def moving_average_crossover_50_200(bars):
    """Buys when the 50-day exponential average rises above the one of 200 days."""
    fast, slow = (bars["Close"].ewm(span=span, adjust=False, min_periods=span).mean() for span in (50, 200))
    return long_short(starts(fast > slow) & slow.shift(1).notna())


@rank_rule("fifty_two_week_high_momentum", hold=SHORTEST_MONTH)
def fifty_two_week_high_momentum(closes):
    """Every month buys the 30% of the stocks nearest to their highest close of a year and sells the 30% farthest away."""
    return both_ends((closes / closes.rolling(YEAR).max()).rank(axis=1, pct=True), 0.3, month_end(closes.index))


@rank_rule("cross_sectional_momentum_12_1", hold=SHORTEST_MONTH)
def cross_sectional_momentum_12_1(closes):
    """Every month buys the 30% with the best return of the year before the last month and sells the worst 30%."""
    past = closes.shift(MONTH) / closes.shift(YEAR) - 1
    return both_ends(past.rank(axis=1, pct=True), 0.3, month_end(closes.index))


@price_rule("time_series_momentum_12_month", hold=SHORTEST_MONTH)
def time_series_momentum_12_month(bars):
    """Every month buys each stock that rose over the last year and sells short each that fell."""
    past = bars["Close"].pct_change(YEAR, fill_method=None)
    first = month_end(bars.index)
    return long_short((past > 0) & first, (past < 0) & first)


@price_rule("macd_signal_line_crossover", hold=10)
def macd_signal_line_crossover(bars):
    """Buys when the MACD (12, 26) rises above its signal line (9)."""
    fast, slow = (bars["Close"].ewm(span=span, adjust=False, min_periods=span).mean() for span in (12, 26))
    macd = fast - slow
    signal = macd.ewm(span=9, adjust=False, min_periods=9).mean()
    return long_short(starts(macd > signal) & signal.shift(1).notna())


@price_rule("adx_directional_movement_crossover", hold=10)
def adx_directional_movement_crossover(bars):
    """Buys when +DI rises above -DI while the ADX (14) is above 25."""
    up, down = bars["High"].diff(), -bars["Low"].diff()

    def smooth(values):
        return values.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()

    span = smooth(true_range(bars))
    plus = 100 * smooth(up.where((up > down) & (up > 0), 0.0)) / span
    minus = 100 * smooth(down.where((down > up) & (down > 0), 0.0)) / span
    strong = smooth(100 * (plus - minus).abs() / (plus + minus)) > 25
    return long_short(starts(plus > minus) & strong)


@price_rule("nr7_range_breakout", hold=5)
def nr7_range_breakout(bars):
    """After the narrowest day of seven, follows a close outside its range on the next day."""
    size = bars["High"] - bars["Low"]
    narrow = (size == size.rolling(7).min()).shift(1, fill_value=False)
    return long_short(narrow & (bars["Close"] > bars["High"].shift(1)), narrow & (bars["Close"] < bars["Low"].shift(1)))


@price_rule("bollinger_band_squeeze", hold=10)
def bollinger_band_squeeze(bars):
    """Follows a close outside the bands within five days of their narrowest width in 126 sessions."""
    close = bars["Close"]
    middle, spread = close.rolling(20).mean(), 2 * close.rolling(20).std(ddof=0)
    width = spread / middle
    quiet = (width <= width.rolling(126).min() * 1.05).rolling(5).max().shift(1) > 0
    return long_short(starts(quiet & (close > middle + spread)), starts(quiet & (close < middle - spread)))


@price_rule("volatility_contraction_pattern", hold=20)
def volatility_contraction_pattern(bars):
    """Buys a 20-day high on 40% more volume than usual, in an uptrend, after the daily swings shrank by a quarter."""
    close, volume = bars["Close"], bars["Volume"]
    swing = true_range(bars).rolling(10).mean() / close
    calmer = (swing < 0.75 * swing.shift(20)).shift(1, fill_value=False)
    trend = (close > close.rolling(50).mean()) & (close.rolling(50).mean() > close.rolling(200).mean())
    breakout = close > bars["High"].rolling(20).max().shift(1)
    return long_short(starts(calmer & trend & breakout & (volume > 1.4 * volume.rolling(50).mean())))


@price_rule("keltner_channel_breakout", hold=10)
def keltner_channel_breakout(bars):
    """Follows a close more than two average true ranges (10) away from a 20-day average that moves the same way."""
    close = bars["Close"]
    middle = close.ewm(span=20, adjust=False, min_periods=20).mean()
    width = 2 * true_range(bars).ewm(alpha=1 / 10, adjust=False, min_periods=10).mean()
    return long_short(starts(close > middle + width) & (middle.diff() > 0),
                      starts(close < middle - width) & (middle.diff() < 0))
