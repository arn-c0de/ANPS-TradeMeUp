"""
Agent 3: Entity & Sector Mapping Agent - Extract and map entities

OPTIMIZED VERSION:
- ✅ Scoped sessions with context manager (no shared session)
- ✅ Batch transactions (1 commit per batch instead of N)
- ✅ Proper error handling with rollback
- ✅ No session state leaks between batches
"""
import json
import logging
import math
import re
from datetime import UTC, datetime
from pathlib import Path

import yfinance as yf
from sqlalchemy import Integer, and_, func, select
from sqlalchemy.orm import Session

from src.models.database import get_scoped_session
from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import ENTITIES_KEY, ProcessedNews
from src.models.raw_news import RawNews
from src.services.llm_service import (
    llm_service,
    map_llm_calls,
    shared_prefix,
    truncate_for_prompt,
)
from src.services.market_data import WARM_UP_WORKERS, market_data
from src.services.news_records import is_recent, lock_unchanged
from src.utils.json_helpers import bounded_number, ensure_list, plain_text
from src.utils.warning_filters import silence_third_party_warnings

silence_third_party_warnings()

logger = logging.getLogger(__name__)

# Values the extractor emits when it has no ticker to offer. They arrive as
# ordinary strings, so "None" was being validated as if it were a symbol.
_NULL_TICKER_STRINGS = frozenset({'NONE', 'NULL', 'N/A', 'NA', 'UNKNOWN', '-', ''})

# A ticker is 1-5 letters, optionally followed by an exchange suffix such as
# .DE or .PA, and optionally a share-class marker such as BRK-B.
_TICKER_PATTERN = re.compile(r'^[A-Z]{1,5}(?:[.-][A-Z]{1,4})?$')


# An article can name nothing tradeable, and then never gets a mapping. Without a
# record of the attempt it was sent to the LLM again in every iteration, and
# enough such articles at the top of the queue kept all others from being mapped.
MAX_ENTITY_ATTEMPTS = 3
_ATTEMPTS_KEY = 'entity_attempts'  # in ProcessedNews.llm_metadata


def entity_attempts_left():
    """SQL criterion: another extraction may still yield entities and is worth it."""
    attempts = ProcessedNews.llm_metadata[_ATTEMPTS_KEY].astext.cast(Integer)
    return and_(
        func.coalesce(attempts, 0) < MAX_ENTITY_ATTEMPTS,
        ProcessedNews.news_id.in_(select(RawNews.news_id).where(is_recent())),
    )


def normalize_ticker_symbol(value: str | None) -> str | None:
    """Return ``value`` as a well-formed ticker, or None if it is not one.

    Filters out the placeholder strings the extractor uses for "no ticker"
    before any of them reach a market-data lookup.
    """
    if not value or not isinstance(value, str):
        return None

    symbol = value.strip().upper()
    if symbol in _NULL_TICKER_STRINGS:
        return None

    return symbol if _TICKER_PATTERN.match(symbol) else None


def _load_known_tickers() -> frozenset:
    """Tickers from the bundled index constituents.

    These are verifiable without a network call, which keeps the common case
    working when the market-data provider is unreachable.
    """
    path = Path("config/index_constituents.json")
    if not path.exists():
        return frozenset()

    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return frozenset()

    tickers = set()
    for index in data.values():
        if isinstance(index, dict):
            tickers.update(index.get('top_stocks', []))
    return frozenset(t.upper() for t in tickers if isinstance(t, str))


# These words are in headlines on politics, crime and everyday life as well. They
# stand for a fund only if the headline is about markets or the economy.
BROAD_THEMES = frozenset({
    'ai', 'artificial intelligence', 'bank', 'banking', 'financial', 'insurance', 'consumer',
    'technology', 'software', 'chip', 'china', 'chinese', 'japan', 'japanese',
    'europe', 'european',
})
_MARKET_CONTEXT = re.compile(
    r'\b(?:stocks?|shares?|equit(?:y|ies)|markets?|index|etfs?|funds?|invest(?:ors?|ing|ments?)'
    r'|bonds?|yields?|yuan|yen|currenc(?:y|ies)|prices?|inflation|deflation|econom(?:y|ic|ies)'
    r'|gdp|growth|recession|stimulus|exports?|imports?|tariffs?|trade|factory|industrial|output'
    r'|demand|profits?|earnings|revenues?|sales|sector|debuts?|ipos?|rall(?:y|ies|ied)|hawkish'
    r'|dovish|rates?|gains?|losses|slumps?|slides?|falls?|fell|drops?|climbs?|jumps?|surges?'
    r'|soars?|tumbles?|firms|strength|weakness|bulls?|bears?|valuations?|bubble|confidence|sentiment|cautious)\b'
)
# "A billion dollar problem" is no news on the currency, the Bank of Japan no
# commercial bank
_NO_THEME = re.compile(r'\b\w*illion[- ]dollars?\b|\bbank (?=of (?!america\b))|\bcentral banks?\b')

# Funds on American shares, bonds and property say nothing about those elsewhere
US_FUNDS = frozenset({
    'XLF', 'KBE', 'KIE', 'XLP', 'XLY', 'XRT', 'XLI', 'XLU', 'XLV', 'XLB', 'VNQ', 'XLRE',
    'AGG', 'TLT', 'LQD', 'HYG', 'XLK', 'QQQ', 'IGV',
})
_FOREIGN = re.compile(
    r"\b(?:asian?|chin(?:a|ese)|hong kong|japan(?:ese)?|indian?|(?:south )?korean?|taiwan(?:ese)?"
    r"|europe(?:an)?|euro zone|german[y]?|french|france|ital(?:y|ian)|spain|spanish|swiss|uk"
    r"|brit(?:ain|ish)|ftse|dax|nikkei|canad(?:a|ian)|australian?|brazil(?:ian)?|russian?"
    r"|mexic(?:o|an)|turk(?:ey|ish)|israeli?|singapore|indonesian?|pakistani?)\b"
)
# In the original spelling: "us" is also a pronoun
_AMERICAN = re.compile(r'\bUS\b|\bU\.S\.|\bAmerican?\b|\bWall Street\b|\bS&P\b|\bNasdaq\b|\bFed\b')

# Exchanges to search when a symbol belongs to someone else in New York
HOME_EXCHANGES = ('.L', '.PA', '.DE')


# Prompt budget for the extraction call, in approximate tokens. Entity
# extraction needs enough of the article to see who is being discussed, but
# not the whole body: the names cluster near the top, and the key-facts path
# below is usually much shorter than this ceiling anyway.
EXTRACTION_CONTENT_TOKENS = 750


class EntityMappingAgent:
    """
    Agent 3: Entity & Sector Mapping Agent

    Responsibilities:
    - Named Entity Recognition (companies, people, locations)
    - Ticker symbol mapping
    - Sector classification
    - Exposure type detection (direct/indirect/supply_chain)

    PERFORMANCE OPTIMIZATIONS:
    - Uses scoped sessions for isolation
    - Batch commits (creates all entities and mappings in single transaction)
    - Continues processing even if individual items fail
    """

    # Analyst and financial service firms to EXCLUDE (not companies to trade)
    # These are often mentioned in news as the source/analyst, not as the subject
    ANALYST_FIRMS = {
        'Oppenheimer', 'oppenheimer', 'Oppenheimer & Co',
        'Wells Fargo Securities', 'wells fargo securities',
        'RBC Capital', 'RBC Capital Markets', 'rbc capital',
        'TD Cowen', 'td cowen', 'Cowen',
        'Scotiabank', 'scotiabank', 'Scotia Capital',
        'JPMorgan Securities', 'jpmorgan securities',
        'Goldman Sachs Research', 'goldman sachs research',
        'Morgan Stanley Research', 'morgan stanley research',
        'BofA Securities', 'bofa securities', 'Bank of America Securities',
        'Barclays Capital', 'barclays capital',
        'Citi Research', 'citi research', 'Citigroup Global Markets',
        'Deutsche Bank Securities', 'deutsche bank securities',
        'Credit Suisse Securities', 'credit suisse securities',
        'UBS Securities', 'ubs securities',
        'Jefferies', 'jefferies',
        'Piper Sandler', 'piper sandler',
        'Raymond James', 'raymond james',
        'Stifel', 'stifel',
        'Evercore ISI', 'evercore',
        'Bernstein Research', 'bernstein',
        'Wedbush Securities', 'wedbush',
        'Needham', 'needham',
        'Truist Securities', 'truist securities',
        'KeyBanc', 'keybanc',
        'Baird', 'baird',
        'BMO Capital', 'bmo capital',
        'BTIG', 'btig',
        'Canaccord Genuity', 'canaccord',
        'Mizuho Securities', 'mizuho securities',
        'Loop Capital', 'loop capital',
    }

    # Non-tradeable entities to exclude (government agencies, crypto, etc.)
    # Consecutive transport failures before ticker verification is treated as
    # unavailable for the rest of the batch.
    MAX_TRANSPORT_FAILURES = 3

    # Symbols verifiable without a network call.
    KNOWN_TICKERS = _load_known_tickers()

    EXCLUDE_ENTITIES = {
        # Government/Regulatory
        'SEC', 'sec', 'Securities and Exchange Commission',
        'BoJ', 'boj', 'Bank of Japan',
        'Fed', 'Federal Reserve', 'FRB',
        'ECB', 'European Central Bank',
        'RBI', 'rbi', 'Reserve Bank of India',
        'BJP', 'bjp',  # Political party
        'Labour Party', 'Conservative Party',
        # Crypto (these should use crypto tickers like BTC-USD, ETH-USD)
        'Bitcoin', 'Ethereum', 'Cardano', 'Polkadot', 'Filecoin',
        'Uniswap', 'Chainlink', 'Avalanche', 'Solana', 'Cosmos',
        # Cloud/Tech platforms (part of parent companies)
        'AWS', 'aws', 'Amazon Web Services',  # Part of AMZN
        'Azure', 'azure',  # Part of MSFT
        'Google Cloud', 'GCP',  # Part of GOOGL
        # Generic/Non-specific
        'Company', 'companies', 'Corporation',
    }

    # Common sector mappings
    SECTORS = {
        'Technology': 'TECH',
        'Finance': 'FIN',
        'Healthcare': 'HEALTH',
        'Energy': 'ENERGY',
        'Consumer': 'CONSUMER',
        'Industrial': 'INDUST',
        'Materials': 'MAT',
        'Utilities': 'UTIL',
        'Real Estate': 'REIT',
        'Telecom': 'TELECOM'
    }

    # Theme/Sector to ETF mappings for macro/sector news
    THEME_TO_ETF = {
        # Major Indices
        's&p 500': [('SPY', 'S&P 500 ETF')],
        's&p': [('SPY', 'S&P 500 ETF')],
        'nasdaq': [('QQQ', 'Nasdaq-100 ETF')],
        'dow jones': [('DIA', 'Dow Jones ETF')],
        'russell': [('IWM', 'Russell 2000 ETF')],

        # Sectors
        'technology': [('XLK', 'Technology Sector ETF'), ('QQQ', 'Tech-heavy Nasdaq')],
        'tech sector': [('XLK', 'Technology Sector ETF')],
        'software': [('IGV', 'Software ETF')],
        'semiconductor': [('SMH', 'Semiconductor ETF'), ('SOXX', 'Semiconductor ETF')],
        'chipmaker': [('SMH', 'Semiconductor ETF')],
        'chip': [('SMH', 'Semiconductor ETF')],
        'ai': [('BOTZ', 'AI & Robotics ETF'), ('XLK', 'Technology ETF')],
        'artificial intelligence': [('BOTZ', 'AI & Robotics ETF')],

        'financial': [('XLF', 'Financial Sector ETF')],
        'banking': [('XLF', 'Financial Sector ETF'), ('KBE', 'Bank ETF')],
        'bank': [('XLF', 'Financial Sector ETF'), ('KBE', 'Bank ETF')],
        'insurance': [('KIE', 'Insurance ETF')],

        'healthcare': [('XLV', 'Healthcare Sector ETF')],
        'biotech': [('XBI', 'Biotech ETF'), ('IBB', 'Biotech ETF')],
        'health care': [('XLV', 'Healthcare Sector ETF')],
        'biotechnology': [('XBI', 'Biotech ETF'), ('IBB', 'Biotech ETF')],
        'pharmaceutical': [('XPH', 'Pharmaceutical ETF')],

        'energy': [('XLE', 'Energy Sector ETF')],
        'oil': [('XLE', 'Energy ETF'), ('USO', 'Oil Fund')],
        'natural gas': [('UNG', 'Natural Gas Fund')],
        'clean energy': [('ICLN', 'Clean Energy ETF')],
        'solar': [('TAN', 'Solar ETF')],

        'consumer': [('XLP', 'Consumer Staples ETF'), ('XLY', 'Consumer Discretionary ETF')],
        'retailer': [('XRT', 'Retail ETF')],
        'retail': [('XRT', 'Retail ETF')],

        'industrial': [('XLI', 'Industrial Sector ETF')],
        'aerospace': [('ITA', 'Aerospace ETF')],
        'defense': [('ITA', 'Aerospace & Defense ETF')],

        'real estate': [('VNQ', 'Real Estate ETF'), ('XLRE', 'Real Estate ETF')],
        'reit': [('VNQ', 'REIT ETF')],

        'materials': [('XLB', 'Materials Sector ETF')],
        'gold': [('GLD', 'Gold ETF')],
        'silver': [('SLV', 'Silver ETF')],
        'commodity': [('DBC', 'Commodity ETF')],

        'utility': [('XLU', 'Utilities Sector ETF')],
        'utilities': [('XLU', 'Utilities Sector ETF')],

        # International/Currency
        'china': [('FXI', 'China Large-Cap ETF'), ('MCHI', 'China ETF')],
        'japan': [('EWJ', 'Japan ETF')],
        'japanese yen': [('FXY', 'Japanese Yen ETF')],
        'yen': [('FXY', 'Japanese Yen ETF')],
        'european': [('VGK', 'European ETF')],
        'chinese': [('FXI', 'China Large-Cap ETF'), ('MCHI', 'China ETF')],
        'japanese': [('EWJ', 'Japan ETF')],
        'europe': [('VGK', 'European ETF')],
        'emerging market': [('EEM', 'Emerging Markets ETF')],
        'dollar': [('UUP', 'US Dollar ETF')],

        # Bonds/Fixed Income
        'bond': [('AGG', 'Bond Aggregate ETF'), ('TLT', 'Long-term Treasury ETF')],
        'treasury': [('TLT', '20+ Year Treasury ETF')],
        'corporate bond': [('LQD', 'Corporate Bond ETF')],
        'high yield': [('HYG', 'High Yield Bond ETF')],

        # Volatility
        'volatility': [('VXX', 'VIX Short-term Futures ETF')],
        'vix': [('VXX', 'VIX Futures ETF')],
    }

    # Symbols the provider confirmed. Shared by all instances, because the
    # pipeline builds a new agent for every iteration.
    _verified_symbols: set[str] = set()
    # What the provider says a verified symbol is: (name, quote type)
    _symbol_owners: dict[str, tuple[str, str]] = {}

    def __init__(self):
        """
        Initialize entity mapping agent.

        NOTE: No database session parameter!
        Sessions are created per-operation for isolation.
        """
        self.llm = llm_service

        # Load prompt template
        prompt_path = Path("config/prompts/entity_extraction.txt")
        if prompt_path.exists():
            with open(prompt_path, encoding='utf-8') as f:
                self.prompt_template = f.read()
        else:
            self.prompt_template = self._get_fallback_prompt()

        # Cache for ticker lookups (shared across batches). Holds negative
        # results too, so a name that could not be resolved is not looked up
        # again for every article that mentions it.
        self._ticker_cache = {}

        # Symbols the provider does not know
        self._unknown_symbols: set[str] = set()

        # Circuit breaker around the market-data provider. Reset per batch.
        self._transport_failures = 0
        self._market_data_unreachable = False

    def _get_fallback_prompt(self) -> str:
        """Fallback prompt if file not found."""
        return """Extract entities from the financial news article at the end.

Provide JSON format:
{{
  "entities": [
    {{
      "text": "Apple Inc.",
      "type": "company",
      "ticker": "AAPL",
      "confidence": 0.98,
      "exposure_type": "direct",
      "sentiment": 0.4
    }}
  ]
}}

Types: company, sector
Exposure: direct, indirect, supply_chain
Sentiment: likely effect on the share price of THIS entity, -1.0 to 1.0

Title: {title}
Content: {content}

Respond ONLY with JSON."""

    @staticmethod
    def _theme_pattern(theme: str) -> str:
        """Regex for a theme as a whole word, singular or plural.

        Searching for the bare text found "gold" in Goldman Sachs and "chip" in
        Chipotle.
        """
        if theme.endswith('y'):
            return rf'\b{re.escape(theme[:-1])}(?:y|ies)\b'
        return rf'\b{re.escape(theme)}s?\b'

    def _extract_theme_mappings(self, article: RawNews) -> list[dict]:
        """Extract theme/sector-based ETF mappings from article.

        The headline has to name the theme. Long articles mention many in passing,
        and "NASDAQ: AAPL" is a listing: a report on Dogecoin moved a robotics fund.
        """
        theme_entities = []

        title = _NO_THEME.sub(' ', article.title.lower())
        has_market_context = bool(_MARKET_CONTEXT.search(title))
        is_foreign = bool(_FOREIGN.search(title)) and not _AMERICAN.search(article.title)
        content = f"{article.title} {article.full_text}".lower()

        for theme, etfs in self.THEME_TO_ETF.items():
            pattern = self._theme_pattern(theme)
            if not re.search(pattern, title):
                continue
            if theme in BROAD_THEMES and not has_market_context:
                continue
            match_count = len(re.findall(pattern, content))

            for ticker, name in etfs:
                if is_foreign and ticker in US_FUNDS:
                    continue
                theme_entities.append({
                    'text': name,
                    'type': 'sector_etf',
                    'ticker': ticker,
                    'confidence': 0.75,  # Lower confidence for theme-based
                    'exposure_type': 'indirect',
                    'mention_count': match_count
                })

        # Deduplicate by ticker (keep first occurrence)
        seen_tickers = set()
        unique_entities = []
        for entity in theme_entities:
            if entity['ticker'] not in seen_tickers:
                seen_tickers.add(entity['ticker'])
                unique_entities.append(entity)

        return unique_entities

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
        except Exception as exc:
            self._transport_failures += 1
            if self._transport_failures >= self.MAX_TRANSPORT_FAILURES:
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

    def process_batch(self, limit: int = 20, offset: int = 0) -> dict:
        """
        Process batch of articles without entity mappings.

        PERFORMANCE: Single transaction for entire batch (30x faster)
        SAFETY: Isolated session with automatic cleanup
        STABILITY: Continues processing even if individual items fail

        Args:
            limit: Maximum number of articles to process
            offset: Number of articles to skip (for pagination)

        Returns:
            Statistics dictionary
        """
        # Give the provider a fresh chance each batch: an outage during one
        # batch should not disable verification for the life of the process.
        self._transport_failures = 0
        self._market_data_unreachable = False

        stats = {
            'processed': 0,
            'total_mappings': 0,
            'companies_found': 0,
            'sectors_found': 0,
            'errors': 0
        }

        with get_scoped_session() as db:
            articles = self._find_articles_without_mappings(db, limit, offset)
            stored = self._stored_extractions(db, articles)
            prompts = {
                article.news_id: self._build_extraction_prompt(db, article)
                for article in articles if article.news_id not in stored
            }
            db.expunge_all()  # keep the loaded articles usable after the commit

        if not articles:
            logger.info("No articles to process for entity mapping")
            return stats

        logger.info(f"Processing batch of {len(articles)} articles for entity mapping")

        # The LLM calls run in parallel and with no transaction open
        # Writing the cache costs as much as two prompts, and these calls are rare
        prefix = shared_prefix(self.prompt_template) if len(prompts) > 2 else None
        replies = map_llm_calls(
            lambda prompt: self._request_extraction(prompt, prefix),
            prompts.values(), self.llm.concurrency, first_alone=True,
        )
        found = stored | dict(zip(prompts, replies, strict=True))
        extractions = [found[article.news_id] for article in articles]
        self._verify_suggested_tickers(extractions)

        with get_scoped_session() as db:
            all_entities = []
            all_mappings = []

            unchanged = lock_unchanged(db, articles)
            for article, extraction in zip(articles, extractions, strict=True):
                if str(article.news_id) not in unchanged:
                    logger.info("Article %s changed during its entity mapping", article.news_id)
                    continue
                if isinstance(extraction, Exception):
                    # The provider failed, which says nothing about the article
                    logger.error(f"❌ Error processing article {article.news_id}: {extraction}")
                    stats['errors'] += 1
                    continue

                entities, mappings = self._process_article_no_commit(
                    db, article, extraction or {'entities': []}
                )

                if not mappings:
                    logger.warning(f"  ⚠️ No entities/mappings extracted for article {article.news_id}")
                    conclusive = extraction is not None and not self._transport_failures
                    self._record_attempt(db, article, conclusive)
                    continue

                all_entities.extend(entities)
                all_mappings.extend(mappings)
                stats['processed'] += 1
                stats['total_mappings'] += len(mappings)

                # Count by type
                for entity in entities:
                    if entity.entity_type == 'company':
                        stats['companies_found'] += 1
                    elif entity.entity_type == 'sector':
                        stats['sectors_found'] += 1

            # Several articles can introduce the same entity
            unique_entities = {entity.entity_id: entity for entity in reversed(all_entities)}
            db.bulk_save_objects(unique_entities.values())
            db.bulk_save_objects(all_mappings)

        logger.info(f"Entity mapping complete. Stats: {stats}")
        return stats

    @staticmethod
    def _stored_extractions(db: Session, articles: list[RawNews]) -> dict:
        """Entities that the content analysis already found, by article id.

        Missing for failed analyses and for those made before both shared a call.
        """
        entities = ProcessedNews.llm_metadata[ENTITIES_KEY]
        rows = db.execute(select(ProcessedNews.news_id, entities).where(
            ProcessedNews.news_id.in_([article.news_id for article in articles])
        ))
        return {news_id: {'entities': found} for news_id, found in rows if isinstance(found, list)}

    @staticmethod
    def _record_attempt(db: Session, article: RawNews, conclusive: bool) -> None:
        """Note that an article yielded no mapping.

        A conclusive answer ends the search; an unusable reply or an unreachable
        market data provider uses up one of MAX_ENTITY_ATTEMPTS. Analyzing the
        article again replaces the metadata and so resets the count.
        """
        processed = db.get(ProcessedNews, article.news_id)
        if processed is None:
            return
        metadata = dict(processed.llm_metadata or {})
        metadata[_ATTEMPTS_KEY] = (
            MAX_ENTITY_ATTEMPTS if conclusive else metadata.get(_ATTEMPTS_KEY, 0) + 1
        )
        processed.llm_metadata = metadata

    def _find_articles_without_mappings(self, db: Session, limit: int, offset: int = 0) -> list[RawNews]:
        """
        Find processed articles without entity mappings.

        Args:
            db: Database session
            limit: Maximum number to return
            offset: Number of articles to skip (for pagination)

        Returns:
            List of RawNews objects
        """
        articles = db.scalars(select(RawNews).join(
            ProcessedNews,
            RawNews.news_id == ProcessedNews.news_id
        ).outerjoin(
            NewsEntityMapping,
            RawNews.news_id == NewsEntityMapping.news_id
        ).where(
            NewsEntityMapping.mapping_id.is_(None),
            entity_attempts_left(),
        ).order_by(
            RawNews.published_at.desc()  # Newest first
        ).limit(limit).offset(offset)).all()

        return articles

    def _process_article_no_commit(
        self,
        db: Session,
        article: RawNews,
        extraction: dict | None = None
    ) -> tuple[list[Entity], list[NewsEntityMapping]]:
        """
        Process article and extract entities WITHOUT committing.

        This allows batching multiple articles into a single transaction.

        Args:
            db: Database session
            article: Article to process
            extraction: Extraction result, requested from the LLM if omitted

        Returns:
            Tuple of (entities, mappings) lists (not yet committed)
        """
        try:
            # Extract entities using LLM
            if extraction is None:
                extraction = self._extract_entities(db, article)
            entities_data = extraction.get('entities', [])

            # ✨ NEW: Add theme-based ETF mappings (for macro/sector news)
            theme_entities = self._extract_theme_mappings(article)
            entities_data.extend(theme_entities)

            logger.debug(f"Extracted {len(entities_data)} entities from article {article.news_id} ({len(theme_entities)} theme-based)")

            new_entities = []
            mappings = []
            mapped_ids: set[str] = set()

            def add_mapping(
                entity_id: str, exposure: str, confidence: float, mentions: int,
                sentiment: float | None = None,
            ) -> None:
                # "Apple" and "Apple Inc." resolve to the same ticker. A second
                # mapping would duplicate the impact score and every prediction.
                if entity_id in mapped_ids:
                    return
                mapped_ids.add(entity_id)
                mappings.append(NewsEntityMapping(
                    news_id=str(article.news_id),
                    entity_id=entity_id,
                    exposure_type=exposure,
                    confidence=confidence,
                    mention_count=mentions,
                    sentiment=sentiment,
                    created_at=datetime.now(UTC)
                ))

            article_text = f"{article.title}\n{article.full_text or ''}".lower()
            for ent in entities_data:
                # A malformed entry must not cost the article its other entities
                if not isinstance(ent, dict) or not ent.get('text'):
                    continue
                entity_text = plain_text(ent['text'])
                entity_type = ent.get('type', 'unknown')
                suggested_ticker = ent.get('ticker')
                confidence = bounded_number(ent.get('confidence'), 0.0, 1.0, 0.5)
                exposure_type = plain_text(ent.get('exposure_type')) or 'direct'
                mention_count = int(bounded_number(
                    ent.get('mention_count'), 1, 10_000, max(1, article_text.count(entity_text.lower()))
                ))

                # Handle companies
                if entity_type == 'company':
                    # FILTER OUT ANALYST FIRMS - they're not companies to trade
                    if entity_text in self.ANALYST_FIRMS or entity_text.lower() in self.ANALYST_FIRMS:
                        logger.debug(f"Skipping analyst/financial service firm: {entity_text}")
                        continue

                    # FILTER OUT NON-TRADEABLE ENTITIES
                    # The list is in mixed case ("Fed", "Bitcoin"), so compare without it
                    if entity_text.casefold() in {name.casefold() for name in self.EXCLUDE_ENTITIES}:
                        logger.debug(f"Skipping non-tradeable entity: {entity_text}")
                        continue

                    # Validate ticker
                    ticker = self._normalize_ticker(entity_text, suggested_ticker)

                    # If ticker validation failed, try to find ticker by company name
                    if not ticker:
                        logger.debug(f"Ticker validation failed for '{entity_text}' (suggested: '{suggested_ticker}'). Trying company name lookup...")
                        ticker = self._find_ticker_by_company_name(entity_text)

                    # If still no ticker, SKIP this entity instead of creating a fallback
                    # This prevents creating entities we can't get market data for
                    if not ticker:
                        logger.warning(f"Could not find valid ticker for company '{entity_text}' (suggested: '{suggested_ticker}') - SKIPPING")
                        continue

                    if ticker:
                        # Entity has a valid ticker - proceed with creation
                        entity = self._get_or_create_entity_no_commit(
                            db,
                            entity_id=ticker,
                            entity_type='company',
                            entity_name=entity_text,
                            metadata={
                                'sector': ent.get('sector'),
                                'industry': ent.get('industry'),
                                'suggested_ticker': suggested_ticker,  # Store original suggestion
                                'ticker_validated': True  # If we got here, ticker is validated
                            }
                        )

                        # None means the entity is already stored; the article
                        # still has to be mapped to it.
                        if entity:
                            new_entities.append(entity)
                        add_mapping(
                            ticker, exposure_type, confidence, mention_count,
                            self._valid_sentiment(ent.get('sentiment')),
                        )

                # Handle sectors
                elif entity_type == 'sector':
                    sector_code = self._sector_code(entity_text)

                    # Create or get sector entity
                    entity = self._get_or_create_entity_no_commit(
                        db,
                        entity_id=sector_code,
                        entity_type='sector',
                        entity_name=entity_text,
                        metadata={}
                    )

                    if entity:
                        new_entities.append(entity)
                    add_mapping(sector_code, 'indirect', confidence, mention_count)

                # ✨ NEW: Handle sector ETFs (theme-based mappings)
                elif entity_type == 'sector_etf':
                    ticker = suggested_ticker or ent.get('ticker')

                    if ticker:
                        # Create ETF entity
                        entity = self._get_or_create_entity_no_commit(
                            db,
                            entity_id=ticker,
                            entity_type='etf',
                            entity_name=entity_text,
                            metadata={'category': 'sector_theme'}
                        )

                        if entity:
                            new_entities.append(entity)
                        add_mapping(ticker, 'indirect', confidence, mention_count)

                # Handle people (optional - store as metadata for now)
                elif entity_type == 'person':
                    logger.debug(f"Extracted person: {entity_text} (role: {ent.get('role')})")

            if mappings:
                logger.info(f"Created {len(mappings)} entity mappings for article {article.news_id}")

            return new_entities, mappings

        except Exception as e:
            logger.error(f"Error processing entities for {article.news_id}: {e}", exc_info=True)
            return [], []

    @classmethod
    def _sector_code(cls, sector_name: str) -> str:
        """Map an extracted sector name onto its code ('OTHER' if unknown).

        The extraction prompt's own example is "Technology Sector", so the
        suffix and the casing must not decide whether a sector is recognised.
        """
        name = sector_name.strip().lower().removesuffix('sector').strip()
        codes = {known.lower(): code for known, code in cls.SECTORS.items()}
        return codes.get(name, 'OTHER')

    def _get_or_create_entity_no_commit(
        self,
        db: Session,
        entity_id: str,
        entity_type: str,
        entity_name: str,
        metadata: dict | None = None
    ) -> Entity | None:
        """
        Prepare a new entity WITHOUT committing, unless it is already stored.

        Args:
            db: Database session
            entity_id: Entity ID (ticker or code)
            entity_type: Entity type
            entity_name: Entity name
            metadata: Additional metadata

        Returns:
            New Entity (not yet committed), or None if it already exists
        """
        # Check if entity already exists
        entity = db.scalar(select(Entity).where(
            Entity.entity_id == entity_id
        ).limit(1))

        if entity:
            # Return existing entity
            return None  # Don't include existing entities in bulk save
        else:
            # Create new entity (will be bulk-saved later)
            entity = Entity(
                entity_id=entity_id,
                entity_type=entity_type,
                entity_name=entity_name,
                metadata_=metadata or {},
                created_at=datetime.now(UTC)
            )
            logger.debug(f"Preparing new entity: {entity_id} ({entity_name})")
            return entity

    def _extract_entities(self, db: Session, article: RawNews) -> dict:
        """
        Extract entities from article using LLM.

        Args:
            db: Database session (for fetching related data)
            article: Article to extract from

        Returns:
            Extraction results dictionary
        """
        prompt = self._build_extraction_prompt(db, article)
        return self._request_extraction(prompt) or {'entities': []}

    def _build_extraction_prompt(self, db: Session, article: RawNews) -> str:
        """Fill the prompt template with the best available article content."""
        # Try to get processed version for richer content
        processed = db.scalar(select(ProcessedNews).where(
            ProcessedNews.news_id == article.news_id
        ).limit(1))

        # Build content from available sources
        facts = ensure_list(processed.key_facts) if processed else []
        if facts:
            # Use key facts from processed article (much richer content)
            facts_text = "\n".join([
                str(f.get('fact') or '') if isinstance(f, dict) else str(f)
                for f in facts[:10]  # Use top 10 facts
            ])
            content = facts_text
        else:
            # Fallback to raw text
            content = article.full_text

        # Prepare prompt. Budget in tokens and cut on a sentence boundary,
        # matching the content agent - the previous hard character slice had
        # no stated budget and could hand the model a truncated word.
        return self.prompt_template.format(
            title=article.title,
            content=truncate_for_prompt(content, EXTRACTION_CONTENT_TOKENS),
        )

    @staticmethod
    def _valid_sentiment(value) -> float | None:
        """Sentiment from the LLM within [-1, 1], or None if it is not a number."""
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        return max(-1.0, min(1.0, float(value)))

    def _request_extraction(self, prompt: str, cached_prefix: str | None = None) -> dict | None:
        """Ask the LLM for entities. Needs no database, so it can run on a worker thread.

        Returns:
            The extraction, or None if the reply was unusable
        """
        try:
            result = self.llm.generate_json(prompt, temperature=0.1, cached_prefix=cached_prefix)
        except ValueError as e:
            # JSON parsing failed
            logger.error(f"Error extracting entities: {e}")
            return None

        if not isinstance(result.get('entities'), list):
            logger.warning("LLM result missing or invalid 'entities' field")
            return None

        return result

    def get_statistics(self) -> dict:
        """
        Get entity mapping statistics.

        Uses scoped session for isolation.
        """
        with get_scoped_session() as db:
            total_mappings = db.scalar(select(func.count()).select_from(NewsEntityMapping))
            total_entities = db.scalar(select(func.count()).select_from(Entity))

            # Count by entity type
            by_type = db.execute(select(
                Entity.entity_type,
                func.count(Entity.entity_id).label('count')
            ).group_by(Entity.entity_type)).all()

            # Top entities
            top_entities = db.execute(select(
                NewsEntityMapping.entity_id,
                Entity.entity_name,
                func.count(NewsEntityMapping.mapping_id).label('mention_count')
            ).join(
                Entity,
                NewsEntityMapping.entity_id == Entity.entity_id
            ).group_by(
                NewsEntityMapping.entity_id,
                Entity.entity_name
            ).order_by(
                func.count(NewsEntityMapping.mapping_id).desc()
            ).limit(10)).all()

            return {
                'total_mappings': total_mappings,
                'total_entities': total_entities,
                'by_type': dict(by_type),
                'top_entities': [
                    {'entity_id': eid, 'name': name, 'mentions': count}
                    for eid, name, count in top_entities
                ]
            }
