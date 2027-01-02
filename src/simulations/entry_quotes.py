"""Price at which a simulated trade is opened: the live quote, or that of a past session."""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pandas as pd

from src.models.predictions import Prediction
from src.services.horizon_outcomes import (
    HORIZON_SESSIONS,
    SESSION_CLOSE,
    entry_position,
    forward_return,
    naive_utc,
    normalize_daily_bars,
)
from src.services.market_data import MINOR_UNITS, MarketDataProvider, period_covering

# Sessions of an average volume, as in the quotes of Yahoo, and calendar days that surely contain them
VOLUME_SESSIONS = 63
DAYS_BEFORE_ENTRY = 110


@dataclass(frozen=True)
class PastEntry:
    """What was known when a trade that has ended meanwhile was opened."""
    snapshot: dict  # like a live quote, with the exchange rate of that day as "usd_rate"
    bars: pd.DataFrame  # the sessions before the entry

    def get_historical_data(self, ticker: str, period: str = "", interval: str = "1d") -> pd.DataFrame:
        """Takes the place of the provider for the exit levels, which need the volatility before the entry."""
        return self.bars


class EntryQuotes:
    """Quotes for the simulation engine, which sets ``market_data_provider``."""

    market_data_provider: MarketDataProvider

    def __init__(self):
        self._market_cache: dict[str, dict] = {}
        self._market_cache_ttl = timedelta(minutes=10)

    def _get_market_snapshot(self, ticker: str) -> dict | None:
        now = datetime.now(UTC)
        cached = self._market_cache.get(ticker)
        if cached and now - cached["timestamp"] <= self._market_cache_ttl:
            return cached["data"]

        data = self.market_data_provider.get_live_price(ticker)
        if not data:
            return None

        self._market_cache[ticker] = {"timestamp": now, "data": data}
        return data

    def _daily_bars(self, symbol: str, since: datetime) -> pd.DataFrame | None:
        """Daily bars that begin long enough before ``since`` for averages."""
        days = (datetime.now(UTC) - since).days + DAYS_BEFORE_ENTRY
        return normalize_daily_bars(self.market_data_provider.get_historical_data(
            symbol, period=period_covering(days), interval="1d"))

    def _past_entry(self, prediction: Prediction, known_to_have_ended: bool) -> tuple[bool, PastEntry | None]:
        """Whether the horizon of a prediction is over, and then the entry its return counts from.

        The entry is None if prices are missing. Such a trade must not be opened at
        today's price, which has nothing to do with its result.
        """
        sessions, made_at = HORIZON_SESSIONS.get(prediction.horizon), getattr(prediction, "created_at", None)
        if sessions is None or made_at is None:
            return known_to_have_ended, None
        made_at = made_at if made_at.tzinfo else made_at.replace(tzinfo=UTC)
        # A session never takes less than a calendar day, so new predictions need no download
        if not known_to_have_ended and datetime.now(UTC) - made_at < timedelta(days=sessions):
            return False, None

        bars = self._daily_bars(prediction.entity_id, made_at)
        if bars is None:
            return True, None  # it may be over, so today's price could be the wrong one
        position = entry_position(bars, made_at)
        last = position + sessions
        if last >= len(bars) or bars.index[last] + SESSION_CLOSE > naive_utc(datetime.now(UTC)):
            return known_to_have_ended, None
        if forward_return(bars, made_at, sessions) is None:
            return True, None  # the last session has closed, but its price is not final yet
        quote = self._get_market_snapshot(prediction.entity_id)  # only it knows the currency
        if position == 0 or not quote:
            return True, None

        before, entered_at = bars.iloc[:position], bars.index[position] + SESSION_CLOSE
        price, previous = float(bars["Close"].iloc[position]), float(before["Close"].iloc[-1])
        volume = before["Volume"].tail(VOLUME_SESSIONS).mean() if "Volume" in before else None
        currency = quote.get("currency") or "USD"
        return True, PastEntry({
            "price": price,
            "currency": quote.get("currency"),
            "usd_rate": self._past_usd_rate(MINOR_UNITS.get(currency, currency), made_at),
            "change_percent": (price / previous - 1) * 100 if previous > 0 else None,
            "average_volume": None if volume is None or pd.isna(volume) else float(volume),
            "timestamp": entered_at.to_pydatetime().replace(tzinfo=UTC),
        }, before)

    def _past_usd_rate(self, currency: str, at: datetime) -> float | None:
        if currency == "USD":
            return 1.0
        rates = self._daily_bars(f"{currency}USD=X", at)
        position = 0 if rates is None else entry_position(rates, at)
        return float(rates["Close"].iloc[position - 1]) if position else None

    def _price_in_usd(self, snapshot: dict | None) -> float | None:
        """Price of a quote in USD, in which the costs and limits are; None without an exchange rate."""
        price, currency = (snapshot or {}).get("price") or 0.0, (snapshot or {}).get("currency") or "USD"
        if currency in MINOR_UNITS:
            price, currency = price / 100, MINOR_UNITS[currency]
        if currency == "USD":
            return price
        if "usd_rate" in snapshot:
            rate = snapshot["usd_rate"]
        else:
            rate = (self._get_market_snapshot(f"{currency}USD=X") or {}).get("price")
        return price * rate if rate else None
