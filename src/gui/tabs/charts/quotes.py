"""Current quotes of several symbols for the charts tab."""
import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor

from src.gui.utils.price_format import currency_prefix
from src.services.market_data import market_data

logger = logging.getLogger(__name__)


def load_quotes(symbols: Iterable[str]) -> dict[str, dict]:
    """Quote per symbol with the ``prefix`` of its prices; symbols without a price are left out."""
    def load(symbol: str) -> dict | None:
        try:
            quote = market_data.get_live_price(symbol)
        except Exception as exc:
            logger.warning("No quote for %s (%s)", symbol, type(exc).__name__)
            return None
        # Unknown tickers come with a price of zero
        return {**quote, "prefix": price_prefix(symbol, quote)} if quote and quote.get("price") else None

    symbols = list(dict.fromkeys(symbols))
    if not symbols:
        return {}
    with ThreadPoolExecutor(min(5, len(symbols)), "chart-quotes") as pool:
        return {symbol: quote for symbol, quote in zip(symbols, pool.map(load, symbols), strict=True) if quote}


def price_prefix(symbol: str, quote: dict | None) -> str:
    """What stands before a price. Indices are points, and an unknown currency is not guessed."""
    currency = (quote or {}).get("currency")
    return "" if symbol.startswith("^") or not currency else currency_prefix(currency)
