"""Fixed knowledge of the entity mapping: tickers, sectors, themes and the funds that stand for them."""
import json
import logging
import re
from pathlib import Path

from src.services.market_data import yahoo_symbol

logger = logging.getLogger(__name__)

# Values the extractor emits when it has no ticker to offer. They arrive as
# ordinary strings, so "None" was being validated as if it were a symbol.
_NULL_TICKER_STRINGS = frozenset({'NONE', 'NULL', 'N/A', 'NA', 'UNKNOWN', '-', ''})

# A ticker is 1-5 letters, optionally followed by an exchange suffix such as
# .DE or .PA, and optionally a share-class marker such as BRK-B. Abroad it can
# contain digits, be longer and carry a share class: HEN3.DE, RELIANCE.NS, NOVO-B.CO.
_TICKER_PATTERN = re.compile(
    r'^(?:[A-Z]{1,5}(?:[.-][A-Z]{1,4})?|[A-Z0-9][A-Z0-9&-]{0,15}\.[A-Z]{1,3})$'
)

# Other spellings of a listed share class; one company must not become two entities
_SAME_SHARE = {'BRK': 'BRK.B', 'BRK-B': 'BRK.B', 'BRK.B': 'BRK.B'}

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

    # Yahoo writes share classes with a dash: BF.B is BF-B there
    symbol = _SAME_SHARE.get(symbol) or yahoo_symbol(symbol)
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
# commercial bank. S&P Global is a company that also surveys purchasing managers
_NO_THEME = re.compile(
    r'\b\w*illion[- ]dollars?\b|\bbank (?=of (?!america\b))|\bcentral banks?\b|\bconsumer lending\b'
    r'|\bs&p (?:global|(?:u\.?s\.? )?(?:manufacturing|services|composite))\b'
)

# "China's BYD" names the home of a company and says nothing on the country
_HOME_OF_COMPANY = re.compile(r"\b(?:China|Japan|Europe)['’]s (?=[A-Z])")

def _without_company_homes(title: str) -> str:
    """The title without such origins, unless it capitalizes every word."""
    words = re.findall(r"\b[A-Za-z]{4,}", title)
    if sum(word[0].isupper() for word in words) > 0.7 * len(words):
        return title
    return _HOME_OF_COMPANY.sub('', title)

# Funds on American shares, bonds and property say nothing about those elsewhere
US_FUNDS = frozenset({
    'XLF', 'KBE', 'KIE', 'XLP', 'XLY', 'XRT', 'XLI', 'XLU', 'XLV', 'XLB', 'VNQ', 'XLRE',
    'AGG', 'TLT', 'LQD', 'HYG', 'XLK', 'QQQ', 'IGV',
})

# Sector whose companies a fund holds
FUND_SECTORS = {
    'XLE': 'ENERGY', 'ICLN': 'ENERGY', 'TAN': 'ENERGY',
    'XLK': 'TECH', 'BOTZ': 'TECH', 'SMH': 'TECH', 'SOXX': 'TECH', 'IGV': 'TECH',
    'XLF': 'FIN', 'KBE': 'FIN', 'KIE': 'FIN',
    'XLV': 'HEALTH', 'XBI': 'HEALTH', 'IBB': 'HEALTH', 'XPH': 'HEALTH',
    'XLP': 'CONSUMER', 'XLY': 'CONSUMER', 'XRT': 'CONSUMER',
    'XLI': 'INDUST', 'ITA': 'INDUST',
    'XLB': 'MAT', 'XLU': 'UTIL', 'VNQ': 'REIT', 'XLRE': 'REIT',
}

_FOREIGN = re.compile(
    r"\b(?:asian?|chin(?:a|ese)|hong kong|japan(?:ese)?|indian?|(?:south )?korean?|taiwan(?:ese)?"
    r"|europe(?:an)?|euro zone|german[y]?|deutsche|french|france|ital(?:y|ian)|spain|spanish|swiss|uk"
    r"|brit(?:ain|ish)|ftse|dax|nikkei|canad(?:a|ian)|australian?|brazil(?:ian)?|russian?"
    r"|mexic(?:o|an)|turk(?:ey|ish)|israeli?|singapore|indonesian?|pakistani?)\b"
)

# In the original spelling: "us" is also a pronoun
_AMERICAN = re.compile(r'\bUS\b|\bU\.S\.|\bAmerican?\b|\bWall Street\b|\bS&P\b|\bNasdaq\b|\bFed\b')

# Exchanges to search when a symbol belongs to someone else in New York
HOME_EXCHANGES = ('.L', '.PA', '.DE')

# Companies whose usual name neither leads to their symbol nor appears in their
# registered name, or for which the model keeps naming an outdated symbol.
# Brands stand for the listed owner. Each symbol was checked at the provider.
COMPANY_LISTINGS = {name.casefold(): symbol for symbol, names in {
    '005930.KS': ('Samsung Electronics',),
    '006400.KS': ('Samsung SDI',),
    '2222.SR': ('Aramco', 'Saudi Aramco'),
    '2454.TW': ('MediaTek',),
    '300750.SZ': ('CATL', 'Contemporary Amperex Technology'),
    '4612.T': ('Nippon Paint', 'Nippon Paint Holdings'),
    '8058.T': ('Mitsubishi Corporation', 'Mitsubishi Corp'),
    '9501.T': ('TEPCO', 'Tokyo Electric Power'),
    'ABDN.L': ('Aberdeen', 'Aberdeen Group', 'abrdn'),
    'AWL.NS': ('AWL Agri Business', 'Adani Wilmar'),
    'BBAS3.SA': ('Banco do Brasil',),
    'BT-A.L': ('BT', 'BT Group'),
    'DHL.DE': ('Deutsche Post', 'DHL', 'DHL Group'),
    'EQNR': ('Equinor',),
    'GLE.PA': ('Societe Generale', 'Soci\u00e9t\u00e9 G\u00e9n\u00e9rale', 'SocGen'),
    'GOKEX.NS': ('Gokaldas', 'Gokaldas Exports'),
    'JBS': ('JBS',),
    'KER.PA': ('Kering', 'Gucci'),
    'MFEB.MI': ('MFE', 'MediaForEurope'),
    'MUL.L': ('Mulberry',),
    'O39.SI': ('OCBC',),
    'RCO.PA': ('Remy Cointreau', 'R\u00e9my Cointreau'),
    'SDLF.L': ('Standard Life',),
    'TMPV.NS': ('Jaguar Land Rover', 'Land Rover', 'JLR'),
    'UN0.DE': ('Uniper',),
    'UNI.MI': ('Unipol',),
}.items() for name in names}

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

# Industries by sector. The first match counts: battery storage is energy, and
# commercial real estate no construction.
INDUSTRIES = tuple((code, re.compile(rf'\b(?:{words})\b')) for code, words in (
    ('REIT', r'real estate|reits?|housing|property'),
    ('TELECOM', r'telecom\w*|communications?(?: services)?|wireless'),
    ('HEALTH', r'health ?care|pharma\w*|biotech\w*|drug ?makers?|medical|medicaid|medicare|hospitals?'),
    ('UTIL', r'utilit(?:y|ies)|power grid'),
    ('ENERGY', r'energy|(?<!palm )(?<!olive )oil|crude|natural gas|lng|diesel|gasoline|coal'
               r'|refine(?:rs?|ry|ries)|solar|wind|nuclear|battery storage'),
    ('TECH', r'tech|technology|software|hardware|semiconductors?|chip\w*|cyber ?security|cloud'
             r'|ai|artificial intelligence|data cent(?:er|re)s?|internet'),
    ('FIN', r'(?<!reserve )(?<!central )bank(?:s|ing)?|financ(?:e|ials?)|financial (?:services|firms)|insur(?:ance|ers?)'
            r'|asset manage\w*|payments?|fintech'),
    ('INDUST', r'industrials?|(?<!non-)manufactur\w*|aerospace|defen[cs]e|airlines?|aviation|rail\w*'
               r'|shipping|logistics|transport\w*|construction|machinery'),
    ('MAT', r'materials?|metals?|min(?:ing|ers?)|copper|gold|silver|steel|alumini?um|rare[- ]earths?'
            r'|ferroalloys|chemicals?'),
    ('CONSUMER', r'consumers?|retail\w*|auto(?:s|motive|makers?)?|(?:auto|car) parts|cars|vehicles'
                 r'|restaurants?|luxury(?: goods)?|cruises?|travel|hotels?|leisure|food|beverages?|apparel'),
))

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
