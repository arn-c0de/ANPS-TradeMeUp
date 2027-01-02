"""
Live Market Data Provider
Fetches real-time stock market data from various sources
"""
import logging
import math
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta

import pandas as pd
import yfinance as yf

from src.utils.warning_filters import silence_third_party_warnings

silence_third_party_warnings()

logger = logging.getLogger(__name__)

# Yahoo quotes some exchanges in hundredths of the currency
MINOR_UNITS = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}

# Historical bars change at most once per trading day, but an unbounded cache
# would pin a stale snapshot for the whole process lifetime.
HISTORICAL_CACHE_TTL = 300  # seconds
MINUTE_BARS_CACHE_TTL = 50  # seconds; the 1-minute chart refreshes every minute
HISTORICAL_CACHE_MAX_ENTRIES = 256

# A symbol without data is not requested again for this long. Without it, a
# delisted ticker cost a network round trip for every prediction that names it.
FAILED_FETCH_TTL = 60  # seconds

# Downloads in flight while warming up. The rate limit still spaces the requests.
WARM_UP_WORKERS = 8

# Inside serve_stale(), data up to this age is returned at once and renewed meanwhile
STALE_QUOTE_LIMIT = 600  # seconds
STALE_HISTORY_LIMIT = 3600  # seconds; only for daily bars

EARNINGS_CACHE_TTL = 3600  # seconds
EARNINGS_REPORTS = 12  # enough past reports to tell how large a usual surprise is

SEARCH_CACHE_MAX_ENTRIES = 500

MAX_SYMBOL_LENGTH = 12  # funds such as 0P0000XYZ1.F have the longest ones

# Periods yfinance accepts, with the number of days each one covers
_PERIODS_BY_DAYS = ((7, '7d'), (30, '1mo'), (90, '3mo'), (180, '6mo'), (365, '1y'), (730, '2y'),
                    (1826, '5y'), (3652, '10y'))
_LONGEST_PERIOD = 'max'


def period_covering(days: int) -> str:
    """Shortest yfinance period reaching ``days`` back from now.

    Requests of similar length share one cache entry this way.
    """
    return next((period for limit, period in _PERIODS_BY_DAYS if days <= limit), _LONGEST_PERIOD)


def yahoo_symbol(symbol: str) -> str:
    """Yahoo writes US share classes with a dash: BRK.B is BRK-B there.

    Exchange suffixes such as .DE or .L stay; no exchange uses .A or .B.
    """
    return f"{symbol[:-2]}-{symbol[-1]}" if symbol.endswith((".A", ".B")) else symbol


_stale_allowed: ContextVar[bool] = ContextVar("stale_market_data_allowed", default=False)


@contextmanager
def serve_stale(allowed: bool = True) -> Iterator[None]:
    """Within this block, slightly outdated data is returned instead of waiting for Yahoo.

    For displays that refresh themselves: they appear at once, and the next refresh
    shows the data downloaded in the background. Decisions need current prices.
    """
    token = _stale_allowed.set(allowed)
    try:
        yield
    finally:
        _stale_allowed.reset(token)


class MarketDataProvider:
    """Provides real-time and historical market data"""

    def __init__(self):
        self.cache = {}
        self._search_cache: dict[str, list[dict]] = {}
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

        # Downloads for serve_stale(), one at a time per quote or history
        self._renewing: set[tuple] = set()
        self._renewing_lock = threading.Lock()
        self._renewals = ThreadPoolExecutor(WARM_UP_WORKERS, "market-data-renewal")

        self._earnings_cache: dict[str, tuple[float, pd.DataFrame | None]] = {}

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

    def throttle(self, symbol: str) -> None:
        """Wait for a request slot, for callers that query yfinance themselves."""
        self._rate_limit(symbol)

    def warm_up(self, symbols: Iterable[str], period: str = "1mo", quotes: bool = True) -> None:
        """Load quotes and daily bars into the cache, several symbols at a time.

        A batch that then asks for one symbol after the other finds them cached
        instead of waiting for every download in turn. Without ``quotes`` only
        the daily bars are loaded.
        """
        stale = _stale_allowed.get()  # not inherited by the threads

        def load(symbol: str) -> None:
            try:
                with serve_stale(stale):
                    if not quotes or self.get_live_price(symbol):
                        self.get_historical_data(symbol, period=period, interval="1d")
            except Exception as exc:
                logger.debug("Warm-up failed for %s (%s)", symbol, type(exc).__name__)

        symbols = set(symbols)
        if symbols:
            with ThreadPoolExecutor(min(WARM_UP_WORKERS, len(symbols)), "market-data") as pool:
                list(pool.map(load, symbols))

    def get_earnings(self, symbol: str) -> pd.DataFrame | None:
        """Past quarterly reports, oldest first: ``estimate`` and ``reported`` EPS by time (UTC).

        Returns None for symbols without reports, such as funds.
        """
        reports = self._load_earnings(symbol)
        if reports is None:
            return None
        reports = reports.dropna()
        return reports[~reports.index.duplicated()]

    def known_earnings(self, symbol: str) -> tuple[pd.DataFrame | None, bool]:
        """Reports as in ``get_earnings``, with the announced ones, and whether they were ever loaded.

        Never waits: what is missing or old is downloaded in the background. ``reported``
        is empty until a company has published its figures.
        """
        expires, reports = self._earnings_cache.get(symbol, (0.0, None))
        if time.time() >= expires:
            self._renew(("earnings", symbol), self._load_earnings, symbol)
        return reports, symbol in self._earnings_cache

    def _load_earnings(self, symbol: str) -> pd.DataFrame | None:
        """Past and announced reports, from the cache or from Yahoo."""
        with self._fetch_lock(("earnings", symbol)):
            expires, reports = self._earnings_cache.get(symbol, (0.0, None))
            if time.time() < expires:
                return reports
            self._rate_limit(symbol)
            ttl = EARNINGS_CACHE_TTL
            try:
                frame = yf.Ticker(yahoo_symbol(symbol)).get_earnings_dates(limit=EARNINGS_REPORTS)
                reports = None
                if frame is not None and not frame.empty:
                    frame = frame.rename(columns={"EPS Estimate": "estimate", "Reported EPS": "reported"})
                    reports = frame[["estimate", "reported"]].sort_index()
                    reports.index = reports.index.tz_convert("UTC")
            except Exception as exc:
                logger.warning("Earnings of %s not available (%s)", symbol, type(exc).__name__)
                ttl = FAILED_FETCH_TTL  # until then the previous reports stay
            self._earnings_cache[symbol] = (time.time() + ttl, reports)
            return reports

    def _fetch_lock(self, key: tuple) -> threading.Lock:
        """The lock that serialises downloads of one quote or history."""
        return self._fetch_locks.setdefault(key, threading.Lock())

    def _renew(self, key: tuple, download: Callable, *args) -> None:
        """Run a download in the background, unless it is already on its way."""
        with self._renewing_lock:
            if key in self._renewing:
                return
            self._renewing.add(key)

        def run() -> None:
            try:
                download(*args)
            except Exception as exc:
                logger.debug("Renewal failed for %s (%s)", key[0], type(exc).__name__)
            finally:
                with self._renewing_lock:
                    self._renewing.discard(key)

        self._renewals.submit(run)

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
        """yfinance returns None or NaN for fields it has no value for; treat those as 0."""
        try:
            number = float(value) if value is not None else 0.0
        except (TypeError, ValueError):
            return 0.0
        return number if math.isfinite(number) else 0.0

    def get_live_price(self, symbol: str) -> dict | None:
        """
        Get current live price for a symbol

        Args:
            symbol: Stock ticker (e.g., 'AAPL', 'MSFT')

        Returns:
            Dict with price data or None
        """
        # Skip obviously invalid tickers
        if not symbol or len(symbol) > MAX_SYMBOL_LENGTH or symbol.startswith('$'):
            return None

        # Serve from cache only while the quote is still fresh. Older entries
        # stay around as a fallback for when the fetch below fails.
        cached = self._get_cached_data(symbol, max_age=self.cache_timeout)
        if cached:
            return cached

        key = (symbol, 'quote')
        if _stale_allowed.get():
            stale = self._get_cached_data(symbol, max_age=STALE_QUOTE_LIMIT)
            if stale:
                self._renew(key, self.get_live_price, symbol)
                return stale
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
            ticker = yf.Ticker(yahoo_symbol(symbol))
            info = ticker.info

            # Check if info is valid (not empty dict or None)
            if not info or not isinstance(info, dict):
                return None

            # Yahoo answers unknown symbols, and known ones during a disturbance,
            # without a price. Kept as a price of zero, such an answer replaced
            # the last good quote and emptied stored simulations.
            price = self._coerce_price(info.get('currentPrice')) or self._coerce_price(info.get('regularMarketPrice'))
            if price <= 0:
                return None

            # A present-but-None field defeats dict.get()'s default, so every
            # numeric field goes through _coerce_price. Callers compare these
            # against thresholds and would raise on None.
            return {
                'symbol': symbol,
                'price': price,
                'change': self._coerce_price(info.get('regularMarketChange')),
                'change_percent': self._coerce_price(info.get('regularMarketChangePercent')),
                'volume': self._coerce_price(info.get('volume')),
                'average_volume': self._coerce_price(info.get('averageVolume')),
                'market_cap': self._coerce_price(info.get('marketCap')),
                'high': self._coerce_price(info.get('dayHigh')),
                'low': self._coerce_price(info.get('dayLow')),
                'open': self._coerce_price(info.get('open')),
                'previous_close': self._coerce_price(info.get('previousClose')),
                'name': info.get('longName') or info.get('shortName') or symbol,
                'currency': info.get('currency'),  # GBp and the like are hundredths
                'sector': info.get('sector'),
                'asset_type': info.get('quoteType'),
                'market_time': info.get('regularMarketTime'),  # of the last trade, in epoch seconds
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

    def _get_cached_history(self, key: tuple[str, str, str], max_age: float | None = None) -> pd.DataFrame | None:
        """Return a private copy of a cached history frame, or None if expired.

        An expired frame stays for serve_stale() until a new one replaces it.
        """
        entry = self._historical_cache.get(key)
        if not entry:
            return None
        fetched_at, df = entry
        if max_age is None:
            max_age = MINUTE_BARS_CACHE_TTL if key[2] == "1m" else HISTORICAL_CACHE_TTL
        if time.time() - fetched_at >= max_age:
            return None
        # Hand out a copy: callers localize the index or add columns in place,
        # and mutating the cached frame would corrupt every later reader.
        return df.copy()

    def forget_symbol(self, symbol: str) -> None:
        """Download the history again on the next request, after a manual refresh."""
        for key in [key for key in list(self._historical_cache) if key[0] == symbol]:
            self._historical_cache.pop(key, None)
        for key in [key for key in list(self._failed_at) if key[0] == symbol]:
            self._failed_at.pop(key, None)

    def forget_quote(self, symbol: str) -> None:
        """Download the quote again on the next request; the old one stays as a fallback."""
        quote = self.cache.get(symbol)
        if quote:
            self.cache[symbol] = {**quote, 'timestamp': quote['timestamp'] - timedelta(seconds=self.cache_timeout)}
        self._failed_at.pop((symbol, 'quote'), None)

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
        if not symbol or len(symbol) > MAX_SYMBOL_LENGTH or symbol.startswith('$'):
            return None

        return self._get_history(symbol, period, interval)

    def _get_history(self, symbol: str, period: str, interval: str) -> pd.DataFrame | None:
        """History from the cache, or downloaded once for all concurrent callers."""
        key = (symbol, period, interval)
        cached = self._get_cached_history(key)
        if cached is not None:
            return cached
        if interval == "1d" and _stale_allowed.get():
            stale = self._get_cached_history(key, max_age=STALE_HISTORY_LIMIT)
            if stale is not None:
                self._renew(key, self._get_history, symbol, period, interval)
                return stale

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
            ticker = yf.Ticker(yahoo_symbol(symbol))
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

    def find_symbols(self, query: str) -> list[dict]:
        """Securities that Yahoo finds for a name or ticker: ``symbol``, ``name`` and ``exchange``."""
        key = query.strip().lower()
        if len(key) < 2:
            return []
        if key in self._search_cache:
            return self._search_cache[key]
        try:
            found = yf.Search(key, max_results=8, news_count=0).quotes
        except Exception as exc:
            logger.warning("Symbol search not available (%s)", type(exc).__name__)
            return []
        results = [
            {"symbol": item["symbol"], "name": item.get("longname") or item.get("shortname") or item["symbol"],
             "exchange": item.get("exchDisp") or ""}
            for item in found if item.get("symbol") and len(item["symbol"]) <= MAX_SYMBOL_LENGTH
        ]
        if len(self._search_cache) >= SEARCH_CACHE_MAX_ENTRIES:
            self._search_cache.pop(next(iter(self._search_cache)), None)
        self._search_cache[key] = results
        return results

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
                ticker = yf.Ticker(yahoo_symbol(query_upper))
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
        if not symbols:
            return {}
        stale = _stale_allowed.get()  # not inherited by the threads

        def load(symbol: str) -> dict | None:
            with serve_stale(stale):
                return self.get_live_price(symbol)

        with ThreadPoolExecutor(min(WARM_UP_WORKERS, len(symbols)), "market-data") as pool:
            quotes = dict(zip(symbols, pool.map(load, symbols), strict=True))
        return {symbol: quote for symbol, quote in quotes.items() if quote}

    def find_symbol(self, text: str) -> str | None:
        """The symbol of the security Yahoo lists first for an ISIN or a name, or None."""
        return next((symbol for symbol, _ in self.find_securities(text)), None)

    def find_securities(self, text: str) -> list[tuple[str, str]]:
        """Symbol and name of the securities Yahoo finds for an ISIN or a name, best first."""
        self._rate_limit(text)
        try:
            matches = yf.Search(text, max_results=8, news_count=0).quotes
        except Exception as exc:
            logger.warning("Symbol lookup failed (%s)", type(exc).__name__)
            return []
        return [
            (match["symbol"], match.get("longname") or match.get("shortname") or match["symbol"])
            for match in matches
            if match.get("quoteType") in ("EQUITY", "ETF", "MUTUALFUND", "CRYPTOCURRENCY")
            and len(match.get("symbol") or "") in range(1, MAX_SYMBOL_LENGTH + 1)
        ]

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
