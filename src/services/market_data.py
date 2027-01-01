"""
Live Market Data Provider
Fetches real-time stock market data from various sources
"""
import logging
import threading
import time
from datetime import datetime

import pandas as pd
import yfinance as yf

from src.utils.warning_filters import silence_third_party_warnings

silence_third_party_warnings()

logger = logging.getLogger(__name__)

# Historical bars change at most once per trading day, but an unbounded cache
# would pin a stale snapshot for the whole process lifetime.
HISTORICAL_CACHE_TTL = 300  # seconds
HISTORICAL_CACHE_MAX_ENTRIES = 256

# A symbol without data is not requested again for this long. Without it, a
# delisted ticker cost a network round trip for every prediction that names it.
FAILED_FETCH_TTL = 60  # seconds

# Periods yfinance accepts, with the number of days each one covers
_PERIODS_BY_DAYS = ((7, '7d'), (30, '1mo'), (90, '3mo'), (180, '6mo'), (365, '1y'), (730, '2y'))
_LONGEST_PERIOD = '5y'


def period_covering(days: int) -> str:
    """Shortest yfinance period reaching ``days`` back from now.

    Requests of similar length share one cache entry this way.
    """
    return next((period for limit, period in _PERIODS_BY_DAYS if days <= limit), _LONGEST_PERIOD)


class MarketDataProvider:
    """Provides real-time and historical market data"""

    def __init__(self):
        self.cache = {}
        self.cache_timeout = 60  # seconds a live quote counts as fresh
        self.cache_max_age = 3600  # 1 hour max for fallback when a fetch fails

        # Historical data cache: (symbol, period, interval) -> (fetched_at, DataFrame)
        self._historical_cache: dict[tuple[str, str, str], tuple[float, pd.DataFrame]] = {}

        # Rate limiting to avoid yfinance "Too Many Requests" errors.
        # Callbacks run on Dash worker threads, so the counters need a lock.
        self._rate_limit_lock = threading.Lock()
        self._last_request_time = {}
        self._min_request_interval = 0.1  # 100ms between requests per ticker
        self._global_last_request = time.time()
        self._global_min_interval = 0.05  # 50ms between any requests

        # Concurrent callers of one quote or history wait for a single download
        self._fetch_locks: dict[tuple, threading.Lock] = {}
        self._failed_at: dict[tuple, float] = {}

        # Suppress yfinance logging
        logging.getLogger('yfinance').setLevel(logging.CRITICAL)

        # Common stock symbols for quick search
        self.common_symbols = {
            # Tech
            'AAPL': 'Apple Inc.', 'MSFT': 'Microsoft Corporation', 'GOOGL': 'Alphabet Inc.',
            'AMZN': 'Amazon.com Inc.', 'META': 'Meta Platforms Inc.', 'NVDA': 'NVIDIA Corporation',
            'TSLA': 'Tesla Inc.', 'NFLX': 'Netflix Inc.', 'AMD': 'Advanced Micro Devices',
            'INTC': 'Intel Corporation', 'ORCL': 'Oracle Corporation', 'CRM': 'Salesforce Inc.',
            # Finance
            'JPM': 'JPMorgan Chase', 'BAC': 'Bank of America', 'WFC': 'Wells Fargo',
            'GS': 'Goldman Sachs', 'MS': 'Morgan Stanley', 'V': 'Visa Inc.', 'MA': 'Mastercard',
            # Healthcare
            'JNJ': 'Johnson & Johnson', 'UNH': 'UnitedHealth Group', 'PFE': 'Pfizer Inc.',
            'ABBV': 'AbbVie Inc.', 'TMO': 'Thermo Fisher', 'ABT': 'Abbott Laboratories',
            # Consumer
            'WMT': 'Walmart Inc.', 'PG': 'Procter & Gamble', 'KO': 'Coca-Cola Company',
            'PEP': 'PepsiCo Inc.', 'COST': 'Costco Wholesale', 'HD': 'Home Depot',
            # Energy
            'XOM': 'Exxon Mobil', 'CVX': 'Chevron Corporation', 'COP': 'ConocoPhillips',
            # Industrial
            'BA': 'Boeing Company', 'CAT': 'Caterpillar Inc.', 'GE': 'General Electric',
            # Indices
            '^GSPC': 'S&P 500', '^DJI': 'Dow Jones', '^IXIC': 'NASDAQ', '^RUT': 'Russell 2000'
        }

    def _rate_limit(self, symbol: str | None = None):
        """Apply rate limiting to avoid yfinance throttling

        Args:
            symbol: Optional ticker symbol for per-ticker rate limiting
        """
        # Reserve a slot under the lock but wait outside it, so that a ticker
        # waiting for its own interval does not hold up all others.
        with self._rate_limit_lock:
            now = time.time()
            slot = max(now, self._global_last_request + self._global_min_interval)
            if symbol:
                slot = max(slot, self._last_request_time.get(symbol, 0) + self._min_request_interval)
                self._last_request_time[symbol] = slot
            self._global_last_request = slot
        if slot > now:
            time.sleep(slot - now)

    def _fetch_lock(self, key: tuple) -> threading.Lock:
        """The lock that serialises downloads of one quote or history."""
        return self._fetch_locks.setdefault(key, threading.Lock())

    def _failed_recently(self, key: tuple) -> bool:
        """Whether the last download for ``key`` returned nothing a moment ago."""
        failed_at = self._failed_at.get(key)
        return failed_at is not None and time.time() - failed_at < FAILED_FETCH_TTL

    def _get_cached_data(self, symbol: str, max_age: float | None = None) -> dict | None:
        """
        Get cached quote if available and not older than ``max_age``.

        Args:
            symbol: Stock ticker
            max_age: Maximum acceptable age in seconds. Defaults to
                ``cache_max_age``, the stale-fallback window used when a live
                fetch fails.

        Returns:
            Cached data dict or None
        """
        cached_data = self.cache.get(symbol)
        if not cached_data:
            return None

        cached_at = cached_data.get('timestamp')
        if cached_at is None:
            return None

        # total_seconds(), not .seconds: timedelta.seconds drops whole days,
        # so a 25-hour-old quote would otherwise report an age of 1 hour.
        age = (datetime.now() - cached_at).total_seconds()
        limit = self.cache_max_age if max_age is None else max_age
        if age < limit:
            logger.debug(f"Returning cached data for {symbol} (age: {age:.0f}s)")
            return cached_data
        return None

    @staticmethod
    def _coerce_price(value) -> float:
        """yfinance returns None for fields it has no value for; treat those as 0."""
        try:
            return float(value) if value is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    def get_live_price(self, symbol: str) -> dict | None:
        """
        Get current live price for a symbol

        Args:
            symbol: Stock ticker (e.g., 'AAPL', 'MSFT')

        Returns:
            Dict with price data or None
        """
        # Skip obviously invalid tickers
        if not symbol or len(symbol) > 10 or symbol.startswith('$'):
            return None

        # Serve from cache only while the quote is still fresh. Older entries
        # stay around as a fallback for when the fetch below fails.
        cached = self._get_cached_data(symbol, max_age=self.cache_timeout)
        if cached:
            return cached

        key = (symbol, 'quote')
        with self._fetch_lock(key):
            # Another thread may have finished the same download meanwhile
            cached = self._get_cached_data(symbol, max_age=self.cache_timeout)
            if cached:
                return cached
            if self._failed_recently(key):
                return self._get_cached_data(symbol)

            data = self._fetch_live_price(symbol)
            if data is None:
                self._failed_at[key] = time.time()
                return self._get_cached_data(symbol)
            self._failed_at.pop(key, None)
            self.cache[symbol] = data
            return data

    def _fetch_live_price(self, symbol: str) -> dict | None:
        """Download the current quote, or None if the provider has none."""
        # Apply rate limiting before making API call
        self._rate_limit(symbol)

        try:
            ticker = yf.Ticker(symbol)
            info = ticker.info

            # Check if info is valid (not empty dict or None)
            if not info or not isinstance(info, dict):
                return None

            # A present-but-None field defeats dict.get()'s default, so every
            # numeric field goes through _coerce_price. Callers compare these
            # against thresholds and would raise on None.
            return {
                'symbol': symbol,
                'price': self._coerce_price(
                    info.get('currentPrice') if info.get('currentPrice') is not None
                    else info.get('regularMarketPrice')
                ),
                'change': self._coerce_price(info.get('regularMarketChange')),
                'change_percent': self._coerce_price(info.get('regularMarketChangePercent')),
                'volume': self._coerce_price(info.get('volume')),
                'market_cap': self._coerce_price(info.get('marketCap')),
                'high': self._coerce_price(info.get('dayHigh')),
                'low': self._coerce_price(info.get('dayLow')),
                'open': self._coerce_price(info.get('open')),
                'previous_close': self._coerce_price(info.get('previousClose')),
                'name': info.get('longName') or symbol,
                'timestamp': datetime.now()
            }
        except Exception as e:
            # Check for rate limiting error
            if "Too Many Requests" in str(e) or "Rate limit" in str(e):
                logger.warning(f"⚠️ Rate limited on {symbol}, using cached/saved data if available")
                return None
            # Only log if it's not a simple "not found" error
            if "404" not in str(e) and "Not Found" not in str(e):
                logger.debug(f"Error fetching price for {symbol}: {e}")
            return None

    def _get_cached_history(self, key: tuple[str, str, str]) -> pd.DataFrame | None:
        """Return a private copy of a cached history frame, or None if expired."""
        entry = self._historical_cache.get(key)
        if not entry:
            return None
        fetched_at, df = entry
        if time.time() - fetched_at >= HISTORICAL_CACHE_TTL:
            self._historical_cache.pop(key, None)
            return None
        # Hand out a copy: callers localize the index or add columns in place,
        # and mutating the cached frame would corrupt every later reader.
        return df.copy()

    def _store_history(self, key: tuple[str, str, str], df: pd.DataFrame) -> None:
        """Cache a history frame, evicting the oldest entry when full."""
        if len(self._historical_cache) >= HISTORICAL_CACHE_MAX_ENTRIES:
            oldest = min(self._historical_cache, key=lambda k: self._historical_cache[k][0])
            self._historical_cache.pop(oldest, None)
        self._historical_cache[key] = (time.time(), df.copy())

    def get_historical_data(
        self,
        symbol: str,
        period: str = "1mo",
        interval: str = "1d"
    ) -> pd.DataFrame | None:
        """
        Get historical OHLCV data

        Args:
            symbol: Stock ticker
            period: Data period (1d, 5d, 1mo, 3mo, 6mo, 1y, 2y, 5y, 10y, ytd, max)
            interval: Data interval (1m, 2m, 5m, 15m, 30m, 60m, 90m, 1h, 1d, 5d, 1wk, 1mo, 3mo)

        Returns:
            DataFrame with OHLCV data
        """
        # Skip obviously invalid tickers
        if not symbol or len(symbol) > 10 or symbol.startswith('$'):
            return None

        return self._get_history(symbol, period, interval)

    def _get_history(self, symbol: str, period: str, interval: str) -> pd.DataFrame | None:
        """History from the cache, or downloaded once for all concurrent callers."""
        key = (symbol, period, interval)
        cached = self._get_cached_history(key)
        if cached is not None:
            return cached

        with self._fetch_lock(key):
            # Another thread may have finished the same download meanwhile
            cached = self._get_cached_history(key)
            if cached is not None:
                return cached
            if self._failed_recently(key):
                return None

            df = self._fetch_history(symbol, period, interval)
            if df is None:
                self._failed_at[key] = time.time()
                return None
            self._failed_at.pop(key, None)
            self._store_history(key, df)
            return df

    def _fetch_history(self, symbol: str, period: str, interval: str) -> pd.DataFrame | None:
        """Download OHLCV bars, or None if the provider has none."""
        # Apply rate limiting before making API call
        self._rate_limit(symbol)

        try:
            ticker = yf.Ticker(symbol)
            df = ticker.history(period=period, interval=interval)

            # Check if DataFrame is valid and not empty
            if df is None or df.empty:
                return None

            return df
        except Exception as e:
            # Check for rate limiting error
            if "Too Many Requests" in str(e) or "Rate limit" in str(e):
                logger.warning(f"⚠️ Rate limited on {symbol}, will use cached/saved data")
                return None
            # Only log if it's not a simple "not found" error
            if "404" not in str(e) and "Not Found" not in str(e) and "delisted" not in str(e):
                logger.debug(f"Error fetching historical data for {symbol}: {e}")
            return None

    def get_intraday_data(self, symbol: str, days: int = 1) -> pd.DataFrame | None:
        """
        Get intraday data with 1-minute intervals

        Args:
            symbol: Stock ticker
            days: Number of days (max 7 for 1m interval)

        Returns:
            DataFrame with intraday data
        """
        return self._get_history(symbol, f"{days}d", "1m")

    def search_symbols(self, query: str, limit: int = 10) -> list[dict]:
        """
        Search for stock symbols matching query

        Args:
            query: Search string (symbol or company name)
            limit: Maximum number of results

        Returns:
            List of matching symbols with metadata
        """
        if not query or len(query) < 1:
            return []

        query_upper = query.upper().strip()
        query_lower = query.lower()
        results = []

        # Search in common symbols
        for symbol, name in self.common_symbols.items():
            if query_upper in symbol or query_lower in name.lower():
                results.append({
                    'symbol': symbol,
                    'name': name,
                    'type': 'INDEX' if symbol.startswith('^') else 'EQUITY'
                })

                if len(results) >= limit:
                    break

        # If no results, try yfinance ticker validation
        if not results and len(query) >= 1:
            try:
                ticker = yf.Ticker(query_upper)
                info = ticker.info
                if info and info.get('symbol'):
                    results.append({
                        'symbol': info.get('symbol', query_upper),
                        'name': info.get('longName', 'Unknown'),
                        'type': info.get('quoteType', 'EQUITY')
                    })
            except Exception as e:
                logger.debug(f"Symbol lookup failed for {query}: {e}")

        return results

    def get_multiple_quotes(self, symbols: list[str]) -> dict[str, dict]:
        """
        Get quotes for multiple symbols at once

        Args:
            symbols: List of stock tickers

        Returns:
            Dict mapping symbol to quote data
        """
        quotes = {}
        for symbol in symbols:
            quote = self.get_live_price(symbol)
            if quote:
                quotes[symbol] = quote
        return quotes

    def get_market_indices(self) -> dict[str, dict]:
        """
        Get major market indices

        Returns:
            Dict with index data
        """
        indices = {
            'S&P 500': '^GSPC',
            'Dow Jones': '^DJI',
            'NASDAQ': '^IXIC',
            'Russell 2000': '^RUT',
            'VIX': '^VIX'
        }

        index_data = {}
        for name, symbol in indices.items():
            data = self.get_live_price(symbol)
            if data:
                index_data[name] = data

        return index_data


# Shared instance. Import this rather than constructing MarketDataProvider():
# separate instances keep separate rate-limit counters and caches, which is
# what triggers yfinance's "Too Many Requests" in the first place.
market_data = MarketDataProvider()
