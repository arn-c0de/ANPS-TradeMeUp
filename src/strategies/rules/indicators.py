"""Systems of technical indicators on daily prices."""
import numpy as np
import pandas as pd

from src.strategies.rules.base import long_short, price_rule, starts
from src.strategies.rules.reversion import rsi, uptrend
from src.strategies.rules.trend import true_range


def _slow_stochastic(bars: pd.DataFrame) -> pd.Series:
    """%K of 14 days, smoothed over three."""
    lowest, highest = bars["Low"].rolling(14).min(), bars["High"].rolling(14).max()
    return (100 * (bars["Close"] - lowest) / (highest - lowest).where(highest > lowest)).rolling(3).mean()


def _money_flow_place(bars: pd.DataFrame) -> pd.Series:
    """-1 for a close at the low of the day, 1 for one at the high."""
    size = bars["High"] - bars["Low"]
    return ((2 * bars["Close"] - bars["High"] - bars["Low"]) / size.where(size > 0)).fillna(0.0)


def _crosses(values: pd.Series, level) -> pd.Series:
    """Days on which the values rise above a level or another series."""
    before = level.shift(1) if isinstance(level, pd.Series) else level
    return (values > level) & (values.shift(1) <= before)


@price_rule("supertrend_flip", hold=20)
def supertrend_flip(bars):
    """Buys when the Supertrend (10 days, 3 average true ranges) turns upwards; held for 20 sessions."""
    middle = (bars["High"] + bars["Low"]) / 2
    swing = 3 * true_range(bars).ewm(alpha=1 / 10, adjust=False, min_periods=10).mean()
    uppers, lowers, closes = (middle + swing).tolist(), (middle - swing).tolist(), bars["Close"].tolist()
    signal = [0.0] * len(bars)
    upper, lower, rising, known = float("nan"), float("nan"), False, False
    for day, close in enumerate(closes):
        if uppers[day] != uppers[day]:  # not enough days yet
            continue
        before = closes[day - 1]
        new_upper = uppers[day] if not known or uppers[day] < upper or before > upper else upper
        new_lower = lowers[day] if not known or lowers[day] > lower or before < lower else lower
        if known and not rising and close > new_upper:
            rising, signal[day] = True, 1.0
        elif rising and close < new_lower:
            rising = False
        upper, lower, known = new_upper, new_lower, True
    return pd.Series(signal, index=bars.index)


@price_rule("parabolic_sar_flip", hold=10)
def parabolic_sar_flip(bars):
    """Buys when the parabolic SAR (0.02, at most 0.2) turns upwards; held for ten sessions."""
    highs, lows = bars["High"].tolist(), bars["Low"].tolist()
    signal = [0.0] * len(bars)
    rising, stop, extreme, speed = True, lows[0], highs[0], 0.02
    for day in range(1, len(bars)):
        high, low = highs[day], lows[day]
        if high != high:  # a day without prices
            continue
        stop += speed * (extreme - stop)
        recent = slice(max(day - 2, 0), day)
        stop = min(stop, *lows[recent]) if rising else max(stop, *highs[recent])
        if rising and low <= stop:
            rising, stop, extreme, speed = False, extreme, low, 0.02
        elif not rising and high >= stop:
            rising, stop, extreme, speed = True, extreme, high, 0.02
            signal[day] = 1.0
        elif (rising and high > extreme) or (not rising and low < extreme):
            extreme, speed = (high if rising else low), min(speed + 0.02, 0.2)
    return pd.Series(signal, index=bars.index)


@price_rule("ichimoku_cloud_confirmed_cross", hold=20)
def ichimoku_cloud_confirmed_cross(bars):
    """Buys when the line of 9 days rises above that of 26, with the close above a rising cloud; held for 20 sessions."""
    def line(length):
        return (bars["High"].rolling(length).max() + bars["Low"].rolling(length).min()) / 2

    fast, slow = line(9), line(26)
    one, two = ((fast + slow) / 2).shift(26), line(52).shift(26)
    return long_short(_crosses(fast, slow) & (bars["Close"] > one) & (one > two))


@price_rule("slow_stochastic_extreme_cross", hold=5)
def slow_stochastic_extreme_cross(bars):
    """Buys when the slow stochastic (14, 3, 3) rises above its average from below 20; held for five sessions."""
    fast = _slow_stochastic(bars)
    slow = fast.rolling(3).mean()
    return long_short(_crosses(fast, slow) & (fast.shift(1) < 20) & (slow.shift(1) < 20))


@price_rule("cci_correction", hold=10)
def cci_correction(bars):
    """Trades with the last extreme of the CCI of 100 days, once the CCI of 20 days returns from a correction."""
    typical = (bars["High"] + bars["Low"] + bars["Close"]) / 3

    def cci(length):
        average = typical.rolling(length).mean()
        windows = np.lib.stride_tricks.sliding_window_view(typical.to_numpy(), length) if len(typical) >= length else None
        spread = pd.Series(np.nan, index=bars.index)
        if windows is not None:
            spread.iloc[length - 1:] = np.abs(windows - windows.mean(axis=1, keepdims=True)).mean(axis=1)
        return (typical - average) / (0.015 * spread.where(spread > 0))

    slow, fast = cci(100), cci(20)
    bias = pd.Series(np.select([slow > 100, slow < -100], [1.0, -1.0], np.nan), index=bars.index).ffill()
    # Armed by an extreme against the bias that came after the last crossing of zero
    extreme = pd.Series(np.select([fast < -100, fast > 100], [1.0, -1.0], np.nan), index=bars.index)
    up, down = _crosses(fast, 0), _crosses(-fast, 0)
    armed = extreme.groupby((up | down).cumsum()).ffill(limit=20).shift(1)
    return long_short(up & (armed > 0) & (bias > 0), down & (armed < 0) & (bias < 0))


@price_rule("money_flow_index_failure_swing", hold=10)
def money_flow_index_failure_swing(bars):
    """Buys when the money flow index (14) was below 20, stays above it on a second dip and passes its last peak."""
    typical = (bars["High"] + bars["Low"] + bars["Close"]) / 3
    flow, change = typical * bars["Volume"], typical.diff()
    gains, losses = (flow.where(side, 0.0).rolling(14).sum() for side in (change > 0, change < 0))
    signal = [0.0] * len(bars)
    peak, dipped, armed = 0.0, False, False
    for day, value in enumerate((100 * gains / (gains + losses)).tolist()):
        if value != value:
            continue
        if value < 20:
            armed, dipped, peak = True, False, 0.0
        elif armed and not dipped:
            dipped = 0 < value < peak
            peak = max(peak, value)
        elif armed and value > peak:
            signal[day], armed = 1.0, False
    return pd.Series(signal, index=bars.index)


@price_rule("obv_sma_crossover", hold=10)
def obv_sma_crossover(bars):
    """Buys when the on-balance volume rises above its average of 50 days; held for ten sessions."""
    volume = (np.sign(bars["Close"].diff()) * bars["Volume"]).cumsum()
    return long_short(_crosses(volume, volume.rolling(50).mean()))


@price_rule("chaikin_money_flow_zero_cross", hold=10)
def chaikin_money_flow_zero_cross(bars):
    """Buys when the Chaikin money flow of 20 days rises above zero; held for ten sessions."""
    flow = (_money_flow_place(bars) * bars["Volume"]).rolling(20).sum() / bars["Volume"].rolling(20).sum()
    return long_short(_crosses(flow, 0))


@price_rule("aroon_trend_state", hold=20)
def aroon_trend_state(bars):
    """Buys when the last high of 25 days gets newer than half of them and the last low older; held for 20 sessions."""
    if len(bars) < 26:
        return pd.Series(0.0, index=bars.index)
    windows = np.lib.stride_tricks.sliding_window_view
    # Sessions since the extreme; of two alike, the newest counts
    highs = np.argmax(windows(bars["High"].to_numpy(), 26)[:, ::-1], axis=1)
    lows = np.argmin(windows(bars["Low"].to_numpy(), 26)[:, ::-1], axis=1)
    state = pd.Series(False, index=bars.index)
    state.iloc[25:] = (100 * (25 - highs) / 25 > 50) & (100 * (25 - lows) / 25 < 50)
    return long_short(starts(state))


@price_rule("kama_price_crossover", hold=10)
def kama_price_crossover(bars):
    """Buys a close above Kaufman's adaptive average (10, 2, 30) after one below it; held for ten sessions."""
    close = bars["Close"]
    efficiency = close.diff(10).abs() / close.diff().abs().rolling(10).sum().where(lambda path: path > 0)
    weights = ((efficiency * (2 / 3 - 2 / 31) + 2 / 31) ** 2).fillna(0.0).tolist()
    closes, average = close.tolist(), []
    for day, value in enumerate(closes):
        before = average[-1] if average else value
        average.append(before if value != value else before + weights[day] * (value - before))
    line = pd.Series(average, index=bars.index).where(efficiency.notna())
    return long_short(_crosses(close, line))


@price_rule("elder_triple_screen", hold=10)
def elder_triple_screen(bars):
    """Buys a close above the high of the day before, after a stochastic below 30, while the weekly MACD improves."""
    close = bars["Close"]
    week = bars.index.to_period("W-FRI")
    weekly = close.groupby(week).last()
    fast, slow = (weekly.ewm(span=span, adjust=False, min_periods=span).mean() for span in (12, 26))
    macd = fast - slow
    better = (macd - macd.ewm(span=9, adjust=False, min_periods=9).mean()).diff() > 0
    # Only weeks that were over
    rising = pd.Series(better.shift(1, fill_value=False).reindex(week).to_numpy(), index=bars.index)
    weak = (_slow_stochastic(bars) < 30).shift(1, fill_value=False)
    return long_short(rising & weak & (close > bars["High"].shift(1)))


@price_rule("connors_double_seven", hold=5)
def connors_double_seven(bars):
    """Buys the lowest close of seven days above the 200-day average; held for five sessions."""
    close = bars["Close"]
    return long_short(uptrend(close) & (close == close.rolling(7).min()))


@price_rule("rsi_divergence_ten_day", hold=10)
def rsi_divergence_ten_day(bars):
    """Buys the lowest close of ten days if the RSI (14) is not at its lowest; held for ten sessions."""
    close = bars["Close"]
    strength = rsi(close, 14)
    return long_short((close < close.shift(1).rolling(9).min()) & (strength >= strength.shift(1).rolling(9).min()))
