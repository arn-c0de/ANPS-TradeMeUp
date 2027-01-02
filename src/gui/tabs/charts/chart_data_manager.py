"""Older bars of the live charts, loaded in portions while scrolling back."""
import logging
import threading
from collections import OrderedDict
from datetime import timedelta

import pandas as pd

from src.services.market_data import market_data, period_covering

logger = logging.getLogger(__name__)

MAX_LOADED_CHARTS = 10

# How much is added each time the first bar comes into view
LOAD_AMOUNTS = {
    "1d_1m": timedelta(days=2),
    "5d_5m": timedelta(days=7),
    "1mo": timedelta(days=90),
    "3mo": timedelta(days=180),
    "6mo": timedelta(days=365),
    "1y": timedelta(days=730),
    "2y": timedelta(days=1095),
    "5y": timedelta(days=1826),
}

# Bar size of the intraday timeframes; all others use daily bars
INTRADAY_INTERVALS = {"1d_1m": "1m", "5d_5m": "5m"}
# Yahoo has no older ones of this size
INTRADAY_LIMIT_DAYS = {"1d_1m": 7, "5d_5m": 30}


class ChartDataManager:
    """Bars of the charts that were scrolled back; the least recently used ones are dropped."""

    def __init__(self):
        self._cache: OrderedDict[tuple[str, str], pd.DataFrame] = OrderedDict()
        self._lock = threading.Lock()

    def load_more_historical(self, symbol: str, timeframe: str, earliest: pd.Timestamp) -> pd.DataFrame | None:
        """The next portion of bars before ``earliest``: empty if there are none, None if the download failed."""
        df = self._bars_before(symbol, timeframe, earliest, LOAD_AMOUNTS[timeframe])
        # Counted from the last bar before the gap: there is no trading on weekends
        return df if df is None or df.empty else df[df.index > df.index[-1] - LOAD_AMOUNTS[timeframe]]

    def close_gap(self, symbol: str, timeframe: str, older: pd.DataFrame, period: pd.DataFrame) -> pd.DataFrame | None:
        """``older`` with the bars up to the start of ``period``, which were traded since it was loaded.

        Without ``older`` if Yahoo no longer has all of them, as the chart would hide the gap. None if the
        download failed.
        """
        end, start = older.index[-1], period.index[0]
        if end >= start:
            return older
        between = self._bars_before(symbol, timeframe, start, start - end)
        if between is None or between.empty or between.index[0] > end:
            return between
        return self.merge(older, between[between.index >= end])

    @staticmethod
    def _bars_before(symbol: str, timeframe: str, earliest: pd.Timestamp, amount: timedelta) -> pd.DataFrame | None:
        """All bars before ``earliest`` of a download that reaches ``amount`` further back."""
        earliest = pd.Timestamp(earliest)
        aware = earliest.tz_localize("UTC") if earliest.tzinfo is None else earliest
        days = (pd.Timestamp.now(tz="UTC") - aware + amount).days + 1
        period = period_covering(min(days, INTRADAY_LIMIT_DAYS.get(timeframe, days)))
        df = market_data.get_historical_data(symbol, period=period, interval=INTRADAY_INTERVALS.get(timeframe, "1d"))
        if df is None or df.empty:
            return None
        df = df.dropna(subset=["Open", "High", "Low", "Close"])
        return df[df.index < (aware.tz_localize(None) if df.index.tz is None else aware)]

    @staticmethod
    def merge(older: pd.DataFrame | None, newer: pd.DataFrame) -> pd.DataFrame:
        """All bars in order; where both have one, the newer values win."""
        if older is None or older.empty:
            return newer
        bars = pd.concat([older, newer])
        return bars[~bars.index.duplicated(keep="last")].sort_index()

    def get_cached_data(self, symbol: str, timeframe: str) -> pd.DataFrame | None:
        with self._lock:
            bars = self._cache.get((symbol, timeframe))
            if bars is None:
                return None
            self._cache.move_to_end((symbol, timeframe))
            return bars.copy()

    def update_cached_data(self, symbol: str, timeframe: str, bars: pd.DataFrame) -> None:
        with self._lock:
            self._cache[symbol, timeframe] = bars.copy()
            self._cache.move_to_end((symbol, timeframe))
            while len(self._cache) > MAX_LOADED_CHARTS:
                self._cache.popitem(last=False)


_chart_data_manager = ChartDataManager()


def get_chart_data_manager() -> ChartDataManager:
    """The instance shared by all sessions."""
    return _chart_data_manager
