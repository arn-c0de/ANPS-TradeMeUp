"""Financial reports of US companies from SEC EDGAR, kept on disk.

Free and without a key. The SEC allows ten requests per second and wants a
``User-Agent``; it may refuse one without a contact address. None is sent unless
the caller passes it, because it would be a personal detail.
"""
import json
import logging
import re
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

from src.services.market_data import yahoo_symbol
from src.utils.http_json import read_json_object, reject_redirect

logger = logging.getLogger(__name__)

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
COMMON_SHARE = re.compile(r"(?![A-Z]{4}[FY]$)[A-Z]{1,5}(-[AB])?")
FUND_WORDS = (" ETF", "SPDR", "ISHARES", "PROSHARES", "GRAYSCALE", "INVESCO QQQ", "BITCOIN", "ETHEREUM",
              " FUND", "SPROTT PHYSICAL")
DEFAULT_USER_AGENT = "python-research-client/1.0"
CACHE_DIR = Path(__file__).resolve().parents[2] / "logs" / "sec"
CACHE_SECONDS = 7 * 24 * 3600
REQUEST_INTERVAL = 0.2  # half of what the SEC allows
TIMEOUT = 30
MAX_JSON_BYTES = 32 * 1024 * 1024


class EdgarRefusedError(Exception):
    """The SEC does not answer this client; further requests would only make it worse."""


class EdgarClient:
    """Downloads one file after the other and remembers them for a week."""

    def __init__(self, user_agent: str = DEFAULT_USER_AGENT, cache_dir: Path = CACHE_DIR):
        self._headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
        self._cache_dir = cache_dir
        self._last_request = 0.0
        self._ciks: dict[str, int] | None = None

    def _load(self, url: str) -> dict | None:
        """Content of a JSON file, or None if the SEC has none."""
        path = self._cache_dir / url.rsplit("/", 1)[1]
        try:
            if time.time() - path.stat().st_mtime < CACHE_SECONDS:
                with path.open("rb") as cached:
                    payload = cached.read(MAX_JSON_BYTES + 1)
                if len(payload) <= MAX_JSON_BYTES:
                    content = json.loads(payload)
                    if isinstance(content, dict):
                        return content
        except (OSError, ValueError, RecursionError):
            pass

        time.sleep(max(0.0, self._last_request + REQUEST_INTERVAL - time.monotonic()))
        self._last_request = time.monotonic()
        try:
            with requests.get(
                url, headers=self._headers, timeout=(5, 10), allow_redirects=False, stream=True,
                hooks={"response": reject_redirect},
            ) as response:
                if response.status_code == 404:
                    return None
                if response.status_code in (403, 429):
                    raise EdgarRefusedError(f"SEC EDGAR answered {response.status_code}")
                response.raise_for_status()
                content = read_json_object(response, max_bytes=MAX_JSON_BYTES, deadline=self._last_request + TIMEOUT)
        except requests.TooManyRedirects as exc:
            raise EdgarRefusedError(f"SEC EDGAR answered {exc.response.status_code}") from None

        self._cache_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self._cache_dir, delete=False) as file:
            temporary = Path(file.name)
            try:
                json.dump(content, file, ensure_ascii=False, separators=(",", ":"))
                file.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        return content

    def largest_companies(self, count: int) -> list[str]:
        """Symbols of the largest companies listed in the US, one per company.

        The SEC sorts its list by size. Funds, and shares traded only over the
        counter (five letters, the last one F or Y), are left out.
        """
        symbols = {}
        for company in (self._load(TICKERS_URL) or {}).values():
            symbol, name = company["ticker"], company["title"].upper()
            if COMMON_SHARE.fullmatch(symbol) and not any(word in name for word in FUND_WORDS):
                symbols.setdefault(company["cik_str"], symbol)
        return list(symbols.values())[:count]

    def company_facts(self, symbol: str) -> dict | None:
        """All reported figures of a company by taxonomy and name, or None if unknown."""
        if self._ciks is None:
            companies = (self._load(TICKERS_URL) or {}).values()
            self._ciks = {company["ticker"]: int(company["cik_str"]) for company in companies}
        cik = self._ciks.get(yahoo_symbol(symbol))
        if cik is None:
            return None
        content = self._load(FACTS_URL.format(cik=cik))
        return content.get("facts") if content else None
