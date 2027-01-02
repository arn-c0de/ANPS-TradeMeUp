"""Candlesticks and chart patterns on daily prices."""
import numpy as np
import pandas as pd

from src.strategies.rules.base import long_short, price_rule, starts


def _falling(close: pd.Series, before: int) -> pd.Series:
    """The close ``before`` sessions ago was below the one five sessions earlier."""
    return close.shift(before) < close.shift(before + 5)


def _body(bars: pd.DataFrame) -> pd.Series:
    """Close minus open, as a share of the range of the day."""
    size = bars["High"] - bars["Low"]
    return (bars["Close"] - bars["Open"]) / size.where(size > 0)


@price_rule("bullish_engulfing", hold=10)
def bullish_engulfing(bars):
    """After a decline, buys when a rising candle encloses the falling one of the day before; held for ten sessions."""
    opened, close = bars["Open"], bars["Close"]
    return long_short(_falling(close, 2) & (close.shift(1) < opened.shift(1))
                      & (opened < close.shift(1)) & (close > opened.shift(1)))


@price_rule("hammer_reversal", hold=5)
def hammer_reversal(bars):
    """After a decline, buys when the day after a hammer closes above its high; held for five sessions."""
    opened, close, high, low = (bars[name] for name in ("Open", "Close", "High", "Low"))
    size, body = high - low, (close - opened).abs()
    top, bottom = np.maximum(opened, close), np.minimum(opened, close)
    hammer = (body > 0) & (body <= 0.3 * size) & (bottom - low >= 2 * body) & (high - top <= 0.1 * size)
    return long_short(hammer.shift(1, fill_value=False) & _falling(close, 2) & (close > high.shift(1)))


@price_rule("morning_star_reversal", hold=3)
def morning_star_reversal(bars):
    """After a decline, buys a large falling, a small and a large rising candle in a row; held for three sessions."""
    opened, close, body = bars["Open"], bars["Close"], _body(bars)
    small = (((close - opened).abs().shift(1) <= 0.5 * (close - opened).abs().shift(2))
             & (np.maximum(opened, close).shift(1) < close.shift(2)))
    middle = (opened.shift(2) + close.shift(2)) / 2
    return long_short(_falling(close, 3) & (body.shift(2) <= -0.6) & small & (body >= 0.6) & (close > middle))


@price_rule("three_white_soldiers", hold=3)
def three_white_soldiers(bars):
    """After a decline, buys three large rising candles that open within the one before; held for three sessions."""
    opened, close = bars["Open"], bars["Close"]
    size = bars["High"] - bars["Low"]
    large = (_body(bars) >= 0.6) & (bars["High"] - close <= 0.2 * size)
    step = (opened > opened.shift(1)) & (opened < close.shift(1)) & (close > close.shift(1))
    return long_short(_falling(close, 3) & (large.rolling(3).sum() == 3) & (step.rolling(2).sum() == 2))


@price_rule("inside_day_mother_bar_breakout", hold=10)
def inside_day_mother_bar_breakout(bars):
    """Buys a close above the day before an inside day, within five sessions and without a close below it."""
    high, low, close = bars["High"], bars["Low"], bars["Close"]
    inside = (high < high.shift(1)) & (low > low.shift(1))
    found = pd.Series(False, index=bars.index)
    for age in range(1, 6):
        top, bottom = high.shift(age + 1), low.shift(age + 1)
        quiet = pd.Series(True, index=bars.index)
        for day in range(1, age):
            quiet &= close.shift(day).between(bottom, top)
        found |= inside.shift(age, fill_value=False) & quiet & (close > top)
    return long_short(found)


@price_rule("bullish_outside_day_reversal", hold=5)
def bullish_outside_day_reversal(bars):
    """After a decline, buys a day that spans the one before and closes above its high; held for five sessions."""
    close = bars["Close"]
    return long_short(_falling(close, 1) & (bars["Low"] < bars["Low"].shift(1)) & (close > bars["High"].shift(1))
                      & (close > bars["Open"]))


@price_rule("bull_flag_breakout", hold=20)
def bull_flag_breakout(bars):
    """Buys a close above a pause of five to fifteen sessions that followed a rise of 10% in a week.

    The pause may give back at most half of the rise; the breakout needs 50% more volume than usual.
    """
    high, low, close, volume = (bars[name] for name in ("High", "Low", "Close", "Volume"))
    busy = volume >= 1.5 * volume.shift(1).rolling(20).mean()
    found = pd.Series(False, index=bars.index)
    for length in range(5, 16):
        end, begin = close.shift(length + 1), close.shift(length + 6)
        pole = end - begin
        top, bottom = high.shift(1).rolling(length).max(), low.shift(1).rolling(length).min()
        calm = (end - bottom <= pole / 2) & (top - bottom <= pole / 2) & (close.shift(1) < end)
        found |= (end >= 1.1 * begin) & calm & (close > top) & busy
    return long_short(starts(found))


@price_rule("bullish_island_reversal", hold=10)
def bullish_island_reversal(bars):
    """After a decline, buys when a gap up leaves two to ten sessions behind that a gap down had cut off."""
    high, low, close = bars["High"], bars["Low"], bars["Close"]
    found = pd.Series(False, index=bars.index)
    for length in range(2, 11):
        top = high.shift(1).rolling(length).max()
        found |= (top < low.shift(length + 1)) & (low > top) & _falling(close, length + 1)
    return long_short(found)


@price_rule("double_bottom_reversal", hold=40)
def double_bottom_reversal(bars):
    """Buys a close above the peak between two lows that are alike, on 50% more volume than usual.

    The lows lie 20 to 90 sessions apart and within 3%, the peak 10% to 20% above them; held for 40 sessions.
    """
    high, low, close, volume = (bars[name].to_numpy() for name in ("High", "Low", "Close", "Volume"))
    usual = bars["Volume"].shift(1).rolling(20).mean().to_numpy()
    deepest = bars["Low"].shift(1).rolling(60).min().to_numpy()
    signal = np.zeros(len(bars))
    deep: list[int] = []  # lows of 60 sessions, which can be the first of the two
    setup = None  # day of the second low, the lower of both, the peak between them
    for day in range(4, len(bars)):
        place = day - 2  # two later sessions confirm a low
        if low[place] < min(low[place - 2], low[place - 1], low[place + 1], low[place + 2]):
            for first in reversed(deep):
                peak = high[first:place].max()
                if 20 <= place - first <= 90 and abs(low[place] / low[first] - 1) <= 0.03 \
                        and 1.1 <= peak / low[first] <= 1.2:
                    setup = (place, min(low[first], low[place]), peak)
                    break
            if low[place] < deepest[place]:
                deep = [*deep, place][-10:]
        if setup is None:
            continue
        second, bottom, peak = setup
        if day - second > 32 or low[day] < bottom:
            setup = None
        elif close[day] > peak:
            signal[day] = float(volume[day] >= 1.5 * usual[day])
            setup = None
    return pd.Series(signal, index=bars.index)


@price_rule("monthly_floor_pivot_reclaim", hold=10)
def monthly_floor_pivot_reclaim(bars):
    """Buys a close back above the pivot point of the last month and below its first resistance; held for ten sessions."""
    month = bars.index.to_period("M")
    last = bars.groupby(month).agg({"High": "max", "Low": "min", "Close": "last"}).shift(1)
    pivot = last.sum(axis=1, min_count=3) / 3
    level, resistance = (pd.Series(values.reindex(month).to_numpy(), index=bars.index)
                         for values in (pivot, 2 * pivot - last["Low"]))
    close = bars["Close"]
    same_month = pd.Series(month == month.to_series().shift(1).to_numpy(), index=bars.index)
    # The purchase is at the next open, when the levels of a new month apply
    following = month.to_series().shift(-1).to_numpy()
    same_month &= pd.isna(following) | (following == month)
    return long_short(same_month & (close.shift(1) <= level) & (close > level) & (close < resistance))
