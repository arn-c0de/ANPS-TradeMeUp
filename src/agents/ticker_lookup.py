"""Find and verify the ticker symbol of a company; used by the entity mapping agent."""
import logging
import re

import yfinance as yf

from src.agents.entity_catalog import (
    COMPANY_LISTINGS,
    HOME_EXCHANGES,
    _load_known_tickers,
    normalize_ticker_symbol,
)
from src.services.llm_service import map_llm_calls
from src.services.market_data import WARM_UP_WORKERS, market_data
from src.utils.warning_filters import silence_third_party_warnings

silence_third_party_warnings()

logger = logging.getLogger(__name__)

PROBE_SYMBOL = "AAPL"  # tells an unknown symbol from a provider without answers


class TickerLookup:
    """Ticker symbols of companies, checked against the market-data provider.

    A base class for agents. It remembers every answer, and stops asking a
    provider that does not respond until :meth:`_reset_provider_state`.
    """
    # Consecutive transport failures before ticker verification is treated as
    # unavailable for the rest of the batch.
    MAX_TRANSPORT_FAILURES = 3

    # Symbols verifiable without a network call.
    KNOWN_TICKERS = _load_known_tickers()

    # Symbols the provider confirmed. Shared by all instances, because the
    # pipeline builds a new agent for every iteration.
    _verified_symbols: set[str] = set()
    # What the provider says a verified symbol is: (name, quote type)
    _symbol_owners: dict[str, tuple[str, str]] = {}

    def __init__(self):
        # Cache for ticker lookups (shared across batches). Holds negative
        # results too, so a name that could not be resolved is not looked up
        # again for every article that mentions it.
        self._ticker_cache = {}

        # Symbols the provider does not know
        self._unknown_symbols: set[str] = set()

        # Circuit breaker around the market-data provider. Reset per batch.
        self._reset_provider_state()

    def _reset_provider_state(self) -> None:
        self._transport_failures = 0  # in the whole batch
        self._consecutive_failures = 0
        self._market_data_unreachable = False

    def _find_ticker_by_company_name(self, company_name: str) -> str | None:
        """
        Try to find ticker symbol by searching with company name.

        Args:
            company_name: Company name to search for

        Returns:
            Ticker symbol if found, None otherwise
        """
        # Check cache first
        if company_name in self._ticker_cache:
            return self._ticker_cache[company_name]

        # A company name is only worth trying as a symbol if it is shaped like
        # one. Passing arbitrary prose to the provider produced one doomed
        # request per entity and, once it started failing, nothing else.
        for name in (company_name,
                     company_name.replace(' Inc.', '').replace(' Corp.', '')
                                 .replace(' LLC', '').replace(',', '').strip()):
            symbol = normalize_ticker_symbol(name)
            if not symbol:
                continue
            if symbol in self.KNOWN_TICKERS or (
                self._verify_ticker_online(symbol) and self._belongs_to(symbol, company_name)
            ):
                self._ticker_cache[company_name] = symbol
                logger.debug(f"Found ticker '{symbol}' for company '{company_name}'")
                return symbol

        return None

    def _verify_ticker_online(self, symbol: str) -> bool | None:
        """Ask the market-data provider whether ``symbol`` exists.

        Returns True (exists), False (definitively unknown), or None when the
        provider could not be reached at all. That third case is the whole
        point of this method: treating an unreachable provider as "unknown
        ticker" silently discarded every entity in the batch.
        """
        if symbol in self._verified_symbols:
            return True
        if symbol in self._unknown_symbols:
            return False
        if self._market_data_unreachable:
            return None

        try:
            market_data.throttle(symbol)
            info = yf.Ticker(symbol).info
            if not (info and info.get('symbol')):
                # yfinance hides server errors behind the same empty reply as
                # an unknown symbol, so ask for one that certainly exists. Every time:
                # an outage can begin in the middle of a batch
                market_data.throttle(PROBE_SYMBOL)
                if not (yf.Ticker(PROBE_SYMBOL).info or {}).get('symbol'):
                    raise ConnectionError("no data for a known symbol either")
            self._consecutive_failures = 0
        except Exception as exc:
            self._transport_failures += 1
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.MAX_TRANSPORT_FAILURES:
                # Stop hammering a provider that is plainly not answering.
                # Without this, every entity paid several multi-second
                # timeouts before being wrongly rejected.
                self._market_data_unreachable = True
                logger.error(
                    "Market data provider unreachable (%s: %s). Ticker verification "
                    "is disabled for the rest of this batch; entities will be kept "
                    "with unverified tickers rather than discarded.",
                    type(exc).__name__,
                    str(exc)[:120],
                )
            return None

        # Delisted symbols come back with the quote type NONE
        if info and info.get('symbol') and info.get('quoteType') != 'NONE':
            self._symbol_owners[symbol] = (
                info.get('longName') or info.get('shortName') or '', info.get('quoteType') or ''
            )
            self._verified_symbols.add(symbol)
            return True

        # A reachable provider that returns nothing usable is a real "no such
        # ticker" answer.
        self._unknown_symbols.add(symbol)
        return False

    def _belongs_to(self, symbol: str, company_name: str) -> bool:
        """Whether a verified symbol that merely repeats the name is that company.

        BYD is listed, but as Boyd Gaming and not as the carmaker, and IMF and RAM
        are funds. Symbols that differ from the name are knowledge of the model.
        """
        if any(char.isdigit() for char in symbol):
            # A model easily gets a number wrong, and the wrong one exists as well
            return self._names_owner(symbol, company_name)
        words = re.findall(r'\w+', company_name.lower())
        if not words or words[0] != symbol.lower():
            return True
        owner, quote_type = self._symbol_owners.get(symbol, ('', ''))
        owner_words = re.findall(r'\w+', owner.lower())
        if words[0] in owner_words:
            return True
        # BBVA is Banco Bilbao Vizcaya Argentaria
        initials = ''.join(word[0] for word in owner_words)
        return quote_type == 'EQUITY' and initials.startswith(words[0])

    def _names_owner(self, symbol: str, company_name: str) -> bool:
        """Whether the listed owner of a symbol bears the name of the company."""
        words = [word for word in re.findall(r'\w+', company_name.lower()) if word != 'the']
        owner = re.findall(r'\w+', self._symbol_owners.get(symbol, ('', ''))[0].lower())
        return bool(words) and words[0] in owner

    def _home_listing(self, symbol: str, company_name: str) -> str | None:
        """The listing abroad that a symbol without its exchange stands for.

        Airbus is AIR in Paris, but AIR in New York is AAR Corp. Names often differ
        for good reasons (Google is Alphabet), so only a match abroad counts.
        """
        if '.' in symbol or '-' in symbol or self._names_owner(symbol, company_name):
            return None
        for exchange in HOME_EXCHANGES:
            listing = symbol + exchange
            if self._verify_ticker_online(listing) and self._names_owner(listing, company_name):
                return listing
        return None

    def _verify_suggested_tickers(self, extractions: list) -> None:
        """Look up all suggested tickers in parallel, ahead of the mapping.

        The mapping asks for one ticker after the other with a transaction open.
        It then finds the answers in the sets of known and unknown symbols.
        """
        symbols = {
            normalize_ticker_symbol(entity.get('ticker'))
            for extraction in extractions if isinstance(extraction, dict)
            for entity in extraction['entities']
            if isinstance(entity, dict) and entity.get('type') == 'company'
            and isinstance(entity.get('ticker'), str)
        }
        symbols -= {None} | self.KNOWN_TICKERS | self._verified_symbols
        map_llm_calls(self._verify_ticker_online, symbols, WARM_UP_WORKERS)

    def _normalize_ticker(self, company_name: str, suggested_ticker: str | None = None) -> str | None:
        """
        Normalize and validate ticker symbol.

        Args:
            company_name: Company name
            suggested_ticker: LLM-suggested ticker

        Returns:
            Validated ticker or None
        """
        # Check cache (negative results are cached as None, so a name that
        # already failed does not pay for another round of lookups)
        # The suggestion is part of the key: "Meta" with the outdated "FB"
        # must not rule out "Meta" with "META" in a later article.
        if listing := COMPANY_LISTINGS.get(company_name.strip().casefold()):
            return listing
        candidate = normalize_ticker_symbol(suggested_ticker)
        cache_key = (company_name, candidate)
        if cache_key in self._ticker_cache:
            return self._ticker_cache[cache_key]

        # Offline fast path: index constituents are known-good, so the common
        # case needs no network call and cannot be broken by an outage.
        if candidate and candidate in self.KNOWN_TICKERS:
            self._ticker_cache[cache_key] = candidate
            return candidate

        if candidate:
            verified = self._verify_ticker_online(candidate)
            if verified is not None and (listing := self._home_listing(candidate, company_name)):
                self._ticker_cache[cache_key] = listing
                return listing
            if verified and self._belongs_to(candidate, company_name):
                self._ticker_cache[cache_key] = candidate
                return candidate
            if verified is None and self._belongs_to(candidate, company_name):
                # Provider unreachable. The symbol is well-formed and came
                # from the extractor, so keep it rather than lose the entity;
                # anything bogus drops out later when no price can be fetched.
                # A mere repetition of the name is no such knowledge.
                logger.warning(
                    "Could not verify ticker '%s' for '%s' (market data unreachable) - "
                    "keeping it unverified",
                    candidate,
                    company_name,
                )
                self._ticker_cache[cache_key] = candidate
                return candidate

        # Suggested ticker was missing or definitively wrong: try the company
        # name itself as a symbol.
        clean_name = normalize_ticker_symbol(
            company_name.replace(' Inc.', '').replace(' Corp.', '').replace(',', '').strip()
        )
        if clean_name and clean_name != candidate:
            if clean_name in self.KNOWN_TICKERS or (
                self._verify_ticker_online(clean_name) and self._belongs_to(clean_name, company_name)
            ):
                self._ticker_cache[cache_key] = clean_name
                return clean_name

        logger.debug(f"Could not validate ticker for: {company_name}")
        self._ticker_cache[cache_key] = None
        return None
