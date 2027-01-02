"""Technical indicators. Every function returns series aligned with its input."""
import pandas as pd


def moving_average(close: pd.Series, window: int) -> pd.Series:
    return close.rolling(window).mean()


def exponential_average(close: pd.Series, window: int) -> pd.Series:
    return close.ewm(span=window, adjust=False, min_periods=window).mean()


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[pd.Series, pd.Series]:
    """Distance of the fast from the slow average, and its signal line."""
    distance = exponential_average(close, fast) - exponential_average(close, slow)
    return distance, distance.ewm(span=signal, adjust=False, min_periods=signal).mean()


def bollinger_bands(close: pd.Series, window: int = 20, width: float = 2.0) -> tuple[pd.Series, pd.Series]:
    """Lower and upper band."""
    middle = close.rolling(window).mean()
    deviation = close.rolling(window).std(ddof=0) * width
    return middle - deviation, middle + deviation


def rsi(close: pd.Series, window: int = 14) -> pd.Series:
    """Relative strength index with Wilder's smoothing, 0 to 100."""
    change = close.diff()
    smoothing = {"alpha": 1 / window, "adjust": False, "min_periods": window}
    gain = change.clip(lower=0).ewm(**smoothing).mean()
    loss = (-change.clip(upper=0)).ewm(**smoothing).mean()
    total = gain + loss
    return (100 * gain / total).where(total > 0, 50.0).where(gain.notna())


def session_vwap(df: pd.DataFrame) -> pd.Series:
    """Volume-weighted average price, restarting with every trading day."""
    typical = (df["High"] + df["Low"] + df["Close"]) / 3
    day = df.index.date
    traded = df["Volume"].groupby(day).cumsum()
    return ((typical * df["Volume"]).groupby(day).cumsum() / traded).where(traded > 0)
