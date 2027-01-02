"""Leading index of every exchange in the top bar."""
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from src.services.market_data import market_data, serve_stale
from src.services.market_hours import EXCHANGES, Exchange, last_close

logger = logging.getLogger(__name__)

# Quotes of indices arrive late, and the closing auction moves them once more
SETTLED_AFTER = timedelta(minutes=45)

_final: dict[str, tuple[datetime, dict]] = {}  # code -> (close the quote belongs to, quote)


def _load(exchange: Exchange, now: datetime) -> dict | None:
    close = last_close(exchange, now)  # None while the exchange is open
    known = _final.get(exchange.code)
    if close and known and known[0] == close:
        return known[1]
    try:
        with serve_stale():  # the top bar must not wait for Yahoo; set here, as threads do not inherit it
            quote = market_data.get_live_price(exchange.index_symbol)
    except Exception as exc:
        logger.warning("No quote for %s (%s)", exchange.index_symbol, type(exc).__name__)
        return None
    if not quote or not quote.get("price"):
        return None
    fetched = quote["timestamp"].astimezone()
    result = {"price": quote["price"], "change": quote["change_percent"],
              "time": quote.get("market_time"), "fetched": int(fetched.timestamp())}
    if close and fetched >= close + SETTLED_AFTER:
        _final[exchange.code] = close, result
    return result


def index_quotes(now: datetime) -> dict[str, dict]:
    """Price, change in percent, time of the last trade and of the download by exchange code.

    A quote from after the close is final, so closed exchanges cause no requests.
    """
    with ThreadPoolExecutor(4, "index-quotes") as pool:
        quotes = pool.map(lambda exchange: _load(exchange, now), EXCHANGES)
        return {exchange.code: quote for exchange, quote in zip(EXCHANGES, quotes, strict=True) if quote}
