"""Invented companies and prices, the same on every run of a day."""
import zlib
from datetime import datetime

import numpy as np
import pandas as pd

COMPANIES = {  # ticker -> (name, sector, topic of its news)
    "NWRB": ("Northwind Robotics", "Industrials", "ai"),
    "HLXM": ("Helix Medical", "Healthcare", "drug_approval"),
    "AURS": ("Aurora Semiconductor", "Technology", "semiconductors"),
    "BLPK": ("Bluepeak Energy", "Energy", "renewables"),
    "CRVL": ("Corvale Logistics", "Industrials", "tariffs"),
    "LMTA": ("Lumenta Software", "Technology", "ai"),
    "ORBT": ("Orbital Foods", "Consumer Defensive", "consumer_demand"),
    "QNTA": ("Quanta Retail", "Consumer Cyclical", "consumer_demand"),
    "STRL": ("Sterling Harbor Bank", "Financial Services", "interest_rates"),
    "VRDA": ("Verda Materials", "Basic Materials", "supply_shortage"),
}
LAST_LEVEL = {  # indices and exchange rates end near a plausible level
    "^GSPC": 6900, "^FTSE": 9800, "^GDAXI": 24800, "^FCHI": 8200, "^SSMI": 13100, "^N225": 50500,
    "^HSI": 26000, "000001.SS": 3950, "^VIX": 15.5, "EURUSD=X": 1.16, "USDEUR=X": 0.862,
}
PERIOD_DAYS = {"1d": 1, "5d": 5, "1mo": 31, "3mo": 92, "6mo": 183, "1y": 366, "2y": 731}
BARS = 900


def history(symbol: str, period: str = "1mo", interval: str = "1d", **_) -> pd.DataFrame:
    """Daily bars of a random walk that depends only on the symbol."""
    seed = zlib.crc32(symbol.encode())
    random = np.random.default_rng(seed)
    days = pd.bdate_range(end=datetime.now().date(), periods=BARS, tz="America/New_York")
    if symbol.endswith("=X"):
        drift, volatility = 0.0, 0.0003
    elif symbol.startswith("^") or symbol in LAST_LEVEL:
        drift, volatility = 0.0, 0.006
    else:
        drift, volatility = 0.0006, 0.014
    close = np.exp(np.cumsum(random.normal(drift, volatility, BARS)))
    close *= LAST_LEVEL[symbol] / close[-1] if symbol in LAST_LEVEL else 40 + seed % 200
    opening = np.r_[close[0], close[:-1]] * (1 + random.normal(0, volatility / 3.5, BARS))
    spread = volatility / 2.3
    bars = pd.DataFrame({
        "Open": opening,
        "High": np.maximum(opening, close) * (1 + abs(random.normal(0, spread, BARS))),
        "Low": np.minimum(opening, close) * (1 - abs(random.normal(0, spread, BARS))),
        "Close": close,
        "Volume": random.integers(8_000_000, 40_000_000, BARS),
    }, index=days)
    return bars[bars.index >= days[-1] - pd.Timedelta(days=PERIOD_DAYS.get(period, 10_000))]


def quote(symbol: str, *_, **__) -> dict:
    bars = history(symbol, "1mo")
    last, before = bars.iloc[-1], float(bars.Close.iloc[-2])
    price = float(last.Close)
    percent = (price / before - 1) * 100
    return {
        "symbol": symbol, "name": symbol, "currency": "USD", "price": price, "previous_close": before,
        "change": price - before, "change_percent": percent, "change_pct": percent,
        "open": float(last.Open), "high": float(last.High), "low": float(last.Low),
        "volume": int(last.Volume), "timestamp": datetime.now(),
    }


def earnings(symbol: str) -> pd.DataFrame | None:
    """Quarterly reports, the next one within the coming weeks; None for other symbols."""
    if symbol not in COMPANIES:
        return None
    random = np.random.default_rng(zlib.crc32(symbol.encode()))
    first = pd.Timestamp.now("UTC").normalize() + pd.Timedelta(days=int(random.integers(3, 26)), hours=21)
    while first.day_of_week > 4:
        first += pd.Timedelta(days=1)
    dates = pd.DatetimeIndex([first - pd.Timedelta(days=91 * i) for i in range(8)][::-1])
    estimate = random.uniform(0.8, 2.5) * np.linspace(1, 1.3, 8)
    reported = estimate * (1 + random.normal(0.02, 0.06, 8))
    reported[-1] = np.nan
    return pd.DataFrame({"estimate": estimate.round(2), "reported": reported.round(2)}, index=dates)
