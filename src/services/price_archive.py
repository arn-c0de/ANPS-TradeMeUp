"""Daily bars of many stocks on disk, for tests over years that must not ask Yahoo again each time."""
import logging
import re
import time
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

from src.services.market_data import market_data

logger = logging.getLogger("backtest")

ARCHIVE = Path(__file__).resolve().parents[2] / "logs" / "prices" / "bars"
COLUMNS = ["Open", "High", "Low", "Close", "Volume"]
MAX_AGE_SECONDS = 3 * 24 * 3600
# Yahoo blocks the whole address after about 1300 histories in a row, and with it the live pipeline
MAX_DOWNLOADS = 400
_RETRY_SECONDS = 3600  # for a stock whose newest session is missing
_PART = 50
_SYMBOL = re.compile(r"[A-Za-z0-9.^=_-]{1,50}")
_PERIOD = re.compile(r"[a-z0-9]{2,4}")


def _read(path: Path, until: date | None) -> pd.DataFrame | None:
    """Stored bars, or None if they are missing, old, damaged or end before ``until``."""
    try:
        age = time.time() - path.stat().st_mtime
        if age >= MAX_AGE_SECONDS:
            return None
        bars = pd.read_csv(path, index_col="Date", parse_dates=["Date"], dtype=dict.fromkeys(COLUMNS, float))
    except (OSError, ValueError):
        return None
    if not isinstance(bars.index, pd.DatetimeIndex) or bars.index.hasnans or list(bars) != COLUMNS:
        return None
    bars.index = bars.index.as_unit("ns")
    if until and age >= _RETRY_SECONDS and (bars.empty or bars.index[-1].date() < until):
        return None
    return bars


def _write(path: Path, bars: pd.DataFrame) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            bars.to_csv(file, index_label="Date")
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def clean_bars(bars: pd.DataFrame, until: date | None = None) -> pd.DataFrame:
    """Finished bars by the exchange's own date, without rows that lack a price.

    ``until`` is the last finished session, if the caller knows it.
    """
    bars = bars.copy()
    if bars.index.tz is not None:
        bars.index = bars.index.tz_localize(None)
    bars.index = bars.index.normalize().as_unit("ns")
    bars = bars[COLUMNS]
    bars = bars.iloc[:-1] if until is None else bars[bars.index <= pd.Timestamp(until)]  # the last one may still move
    bars = bars[(bars[["Open", "High", "Low", "Close"]] > 0).all(axis=1)]
    return bars[~bars.index.duplicated()].astype(float)


def load_bars(symbols: Iterable[str], period: str = "10y", folder: Path | None = None,
              until: date | None = None, *, required_close: date | None = None) -> dict[str, pd.DataFrame]:
    """Daily bars adjusted for splits and dividends. What Yahoo does not deliver is left out.

    ``until`` caps downloads at the last finished session. A missing ``required_close``
    triggers a refresh even during the retry cooldown, retaining cached bars on failure.
    """
    folder = folder or ARCHIVE
    folder.mkdir(parents=True, exist_ok=True)
    symbols = sorted(set(symbols))
    if not _PERIOD.fullmatch(period) or any(not _SYMBOL.fullmatch(symbol) for symbol in symbols):
        raise ValueError("invalid symbol or period")
    paths = {symbol: folder / f"{symbol}.{period}.csv" for symbol in symbols}
    freshness_day = required_close if required_close is not None else until
    loaded = {symbol: bars for symbol, path in paths.items() if (bars := _read(path, freshness_day)) is not None}
    required_day = pd.Timestamp(required_close) if required_close is not None else None
    missing = [
        symbol for symbol in symbols
        if symbol not in loaded or (required_day is not None and required_day not in loaded[symbol].index)
    ][:MAX_DOWNLOADS]
    for start in range(0, len(missing), _PART):
        part = missing[start:start + _PART]
        logger.info("Loading prices, %d of %d", start, len(missing))
        market_data.warm_up(part, period=period, quotes=False)
        received = 0
        for symbol in part:
            bars = market_data.get_historical_data(symbol, period=period)
            if bars is None:
                continue
            cleaned = clean_bars(bars, until)
            if required_day is not None and required_day not in cleaned.index and symbol in loaded:
                continue
            received += 1
            loaded[symbol] = cleaned
            _write(paths[symbol], cleaned)
        if len(part) >= 20 and received < len(part) / 2:
            logger.warning("Yahoo refuses more prices; going on with %d of %d", len(loaded), len(symbols))
            break
    return loaded
