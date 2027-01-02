"""Value, gain and history of the user's portfolio in one currency."""
import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import select

from src.ml.fundamental_signals import paid_prices
from src.models.database import get_scoped_session
from src.models.portfolio import PortfolioAsset, PortfolioCash, PortfolioTransaction
from src.services.market_data import MINOR_UNITS, market_data, period_covering
from src.services.portfolio_ledger import Dividend, Ledger, Lot, Sale, replay

FUND_TYPES = frozenset({"ETF", "MUTUALFUND"})
MAX_HISTORY_DAYS = 5 * 365

BENCHMARK = "EUNL.DE"  # iShares Core MSCI World
# A price this many times above or below the market is probably a typing error
UNUSUAL_PRICE_FACTOR = 3


def quote_price(quote: dict | None) -> tuple[float, str] | None:
    """Price in whole units of a currency, or None without a usable quote."""
    if not quote or not quote.get("price") or not quote.get("currency"):
        return None
    currency = quote["currency"]
    if currency in MINOR_UNITS:
        return quote["price"] / 100, MINOR_UNITS[currency]
    return quote["price"], currency


def daily_closes(symbol: str, period: str, as_paid: bool = False) -> pd.Series | None:
    """Closing prices by calendar day at the exchange.

    Yahoo lowers past prices by later dividends; ``as_paid`` undoes that.
    """
    bars = market_data.get_historical_data(symbol, period=period, interval="1d")
    if bars is None or "Close" not in bars:
        return None
    closes = paid_prices(bars.dropna(subset=["Close"])) if as_paid else bars["Close"].dropna()
    closes.index = pd.DatetimeIndex(closes.index).tz_localize(None).normalize().as_unit("ns")
    closes = closes[~closes.index.duplicated(keep="last")].sort_index()
    return closes if not closes.empty else None


RATE_PERIOD = "max"  # the ledger takes purchases of any age


class CurrencyConverter:
    """Exchange rates into one currency, today's and past ones."""

    def __init__(self, base: str):
        self.base = base
        self._history: dict[str, pd.Series | None] = {}

    def _pair(self, currency: str) -> str:
        return f"{currency}{self.base}=X"

    def history(self, currency: str) -> pd.Series | None:
        if currency not in self._history:
            # All of it: a purchase from before its first day got the oldest rate known
            self._history[currency] = daily_closes(self._pair(currency), RATE_PERIOD)
        return self._history[currency]

    def rate(self, currency: str, on: date | None = None) -> float | None:
        """Value of one unit of ``currency``, on a past day or now."""
        if currency == self.base:
            return 1.0
        if on is None:
            quote = market_data.get_live_price(self._pair(currency))
            if quote and quote.get("price"):
                return quote["price"]
        history = self.history(currency)
        if history is None:
            return None
        past = history[:pd.Timestamp(on or date.today())]
        return float(past.iloc[-1] if len(past) else history.iloc[0])

    def cost(self, lots: Iterable[Lot]) -> float | None:
        """What lots cost at the exchange rates of their purchase days."""
        total = 0.0
        for lot in lots:
            rate = self.rate(lot.currency, lot.bought_on)
            if rate is None:
                return None
            total += float(lot.quantity * lot.unit_cost) * rate
        return total


@dataclass(frozen=True)
class Holding:
    """Shares of one security. Cost, value and change are in the base currency."""
    symbol: str
    name: str
    brokers: tuple[str, ...]
    sector: str
    asset_type: str | None
    prediction_ticker: str
    quantity: float
    first_bought: date
    cost: float | None
    price: float | None = None  # in `currency`
    currency: str | None = None
    value: float | None = None
    day_change: float | None = None

    @property
    def is_fund(self) -> bool:
        return self.asset_type in FUND_TYPES

    @property
    def worth(self) -> float:
        """The value, or the cost while there is no price: better than counting it as nothing."""
        return self.value or self.cost or 0.0

    @property
    def gain(self) -> float | None:
        return None if self.value is None or self.cost is None else self.value - self.cost

    @property
    def gain_pct(self) -> float | None:
        return self.gain / self.cost * 100 if self.gain is not None and self.cost else None


@dataclass(frozen=True)
class Portfolio:
    base: str
    holdings: list[Holding]  # one per security and broker
    ledger: Ledger
    transactions: list[PortfolioTransaction]
    assets: dict[str, PortfolioAsset]
    fx: CurrencyConverter
    cash: list[PortfolioCash] = field(default_factory=list)

    def realized_gain(self, sale: Sale) -> float | None:
        rate, cost = self.fx.rate(sale.currency, sale.sold_on), self.fx.cost(sale.lots)
        return None if rate is None or cost is None else float(sale.proceeds) * rate - cost

    def cash_value(self, brokers: Iterable[str] | None = None) -> float:
        """Cash at today's exchange rates, at all brokers or some."""
        return sum(float(entry.amount) * (self.fx.rate(entry.currency) or 0.0)
                   for entry in self.cash if not brokers or entry.broker in brokers)

    def unconverted(self) -> list[str]:
        """Currencies without an exchange rate; totals leave out what is in them."""
        currencies = {entry.currency for entry in self.cash if entry.amount}
        currencies |= {h.currency for h in self.holdings if h.currency}
        currencies |= {t.currency for t in self.transactions if t.kind != "split"}
        return sorted(currency for currency in currencies if self.fx.rate(currency) is None)

    def dividend_value(self, dividend: Dividend) -> float | None:
        rate = self.fx.rate(dividend.currency, dividend.paid_on)
        return None if rate is None else float(dividend.amount) * rate


def sector_of(asset_type: str | None, sector: str | None) -> str:
    """Sector for display; funds and currencies have none."""
    if asset_type in FUND_TYPES:
        return "Funds"
    return "Crypto" if asset_type == "CRYPTOCURRENCY" else sector or "Unknown"


def load_portfolio(base: str) -> Portfolio:
    """Everything the user holds, at current prices in ``base``."""
    with get_scoped_session() as db:
        transactions = list(db.scalars(select(PortfolioTransaction)))
        assets = {asset.symbol: asset for asset in db.scalars(select(PortfolioAsset))}
        cash = list(db.scalars(
            select(PortfolioCash).order_by(PortfolioCash.broker, PortfolioCash.currency)))
        db.expunge_all()

    ledger, fx = replay(transactions), CurrencyConverter(base)
    quotes = market_data.get_multiple_quotes(sorted({symbol for symbol, _ in ledger.open_lots}))
    holdings = []
    for (symbol, broker), lots in ledger.open_lots.items():
        asset, quote = assets[symbol], quotes.get(symbol)
        quantity = float(sum(lot.quantity for lot in lots))
        holding = Holding(
            symbol, asset.name, (broker,), sector_of(asset.asset_type, asset.sector), asset.asset_type,
            asset.prediction_ticker or symbol, quantity, min(lot.bought_on for lot in lots), fx.cost(lots),
        )
        if priced := quote_price(quote):
            price, currency = priced
            holding = replace(holding, price=price, currency=currency)
            if rate := fx.rate(currency):
                change = (quote.get("change") or 0.0) * price / quote["price"]
                holding = replace(holding, value=quantity * price * rate, day_change=quantity * change * rate)
        holdings.append(holding)
    holdings.sort(key=lambda h: (-(h.value or 0), h.symbol))
    return Portfolio(base, holdings, ledger, transactions, assets, fx, cash)


def _total(values: Iterable[float | None]) -> float | None:
    """Sum, or None if a part is unknown."""
    values = list(values)
    return None if None in values else sum(values)


def combine_brokers(holdings: Iterable[Holding]) -> list[Holding]:
    """One holding per security, whatever broker it is at."""
    by_symbol: dict[str, list[Holding]] = defaultdict(list)
    for holding in holdings:
        by_symbol[holding.symbol].append(holding)
    combined = [
        replace(
            parts[0],
            brokers=tuple(sorted({broker for part in parts for broker in part.brokers})),
            quantity=sum(part.quantity for part in parts),
            first_bought=min(part.first_bought for part in parts),
            cost=_total(part.cost for part in parts),
            value=_total(part.value for part in parts),
            day_change=_total(part.day_change for part in parts),
        )
        for parts in by_symbol.values()
    ]
    return sorted(combined, key=lambda h: (-(h.value or 0), h.symbol))


def _price_on(closes: pd.Series, day: date) -> float:
    """The last close up to a day, or the first one known."""
    past = closes[:pd.Timestamp(day)]
    return float(past.iloc[-1] if len(past) else closes.iloc[0])


def _closes_in_base(symbol: str, period: str, fx: CurrencyConverter) -> pd.Series | None:
    closes, quote = daily_closes(symbol, period), market_data.get_live_price(symbol)
    priced = quote_price(quote)
    if closes is None or not priced:
        return None
    closes = closes * (priced[0] / quote["price"])
    if priced[1] == fx.base:
        return closes
    rates = fx.history(priced[1])
    if rates is None:
        return None
    return closes * rates.reindex(rates.index.union(closes.index)).ffill().bfill().reindex(closes.index)


def _price_factor(
    quote: dict | None, symbol: str, price: float, currency: str, day: date,
) -> tuple[float, float, str] | None:
    """How many times the market price of its day a trade was entered at, that price and its currency."""
    priced = quote_price(quote)
    days = (date.today() - day).days
    if not priced or not price or days > MAX_HISTORY_DAYS:
        return None
    closes = daily_closes(symbol, period_covering(days + 7))
    rate = CurrencyConverter(priced[1]).rate(currency, day)
    if closes is None or not rate:
        return None
    market = _price_on(closes, day) * priced[0] / quote["price"]
    return price * rate / market, market, priced[1]


def unusual_price(quote: dict | None, symbol: str, price: float, currency: str, day: date) -> str | None:
    """Warning if a trade was entered far from the market price of its day."""
    found = _price_factor(quote, symbol, price, currency, day)
    if found is None:
        return None
    factor, market, market_currency = found
    if 1 / UNUSUAL_PRICE_FACTOR < factor < UNUSUAL_PRICE_FACTOR:
        return None
    return (f"{symbol} on {day}: the price is far from the market price of about {market:,.2f} {market_currency}. "
            "Check price and currency. Before a stock split this is normal.")


def pence_as_pounds(portfolio: Portfolio) -> list[PortfolioTransaction]:
    """Trades about a hundred times above the market, of securities quoted in hundredths.

    Prices in pence were once imported from CSV files as pounds.
    """
    found = []
    for t in portfolio.transactions:
        if t.kind not in ("buy", "sell"):
            continue
        quote = market_data.get_live_price(t.symbol)
        if (quote or {}).get("currency") not in MINOR_UNITS:
            continue
        factor = _price_factor(quote, t.symbol, float(t.price), t.currency, t.traded_on)
        if factor and 50 < factor[0] < 200:
            found.append(t)
    return sorted(found, key=lambda t: t.traded_on)


def results_by_year(portfolio: Portfolio, sales: Iterable[Sale],
                    dividends: Iterable[Dividend]) -> dict[int, tuple[float, float]]:
    """Gains of sales and net dividends by calendar year, latest first."""
    years: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for sale in sales:
        years[sale.sold_on.year][0] += portfolio.realized_gain(sale) or 0.0
    for dividend in dividends:
        years[dividend.paid_on.year][1] += portfolio.dividend_value(dividend) or 0.0
    return {year: (gain, paid) for year, (gain, paid) in sorted(years.items(), reverse=True)}


def value_history(
    portfolio: Portfolio, brokers: set[str] | None = None, symbols: set[str] | None = None,
) -> tuple[pd.DataFrame, list[str]]:
    """Daily ``value`` and ``cost`` of the open positions, and the symbols without prices.

    ``benchmark`` is the value if every purchase had gone into a world fund on the
    same day, and every sale had sold the same part of it. Empty without its prices.

    Symbols without prices are left out of both, so that the lines stay comparable.
    """
    def wanted(symbol: str, broker: str) -> bool:
        return (not brokers or broker in brokers) and (symbols is None or symbol in symbols)

    splits = [t for t in portfolio.transactions if t.kind == "split"]
    transactions = [t for t in portfolio.transactions
                    if t.kind in ("buy", "sell") and wanted(t.symbol, t.broker)]
    if not transactions:
        return pd.DataFrame(columns=["value", "cost", "benchmark"]), []
    today = date.today()
    first = min(t.traded_on for t in transactions)
    start = max(first, today - timedelta(days=MAX_HISTORY_DAYS))
    # A few days more, so that a start on a weekend finds a price
    period = period_covering((today - start).days + 7)
    days = pd.date_range(start, today, freq="D")
    traded = sorted({t.symbol for t in transactions})
    market_data.warm_up(traded, period=period)

    def daily(changes: dict[date, float]) -> pd.Series:
        """Running total of changes on each day, including those before the start."""
        steps = pd.Series({pd.Timestamp(day): change for day, change in changes.items()}).sort_index()
        return steps.cumsum().reindex(steps.index.union(days)).ffill().fillna(0.0).reindex(days)

    value, cost, missing = pd.Series(0.0, index=days), pd.Series(0.0, index=days), []
    # Long enough for purchases from before the first day shown
    world = _closes_in_base(BENCHMARK, RATE_PERIOD, portfolio.fx)
    fund_shares: dict[date, float] = defaultdict(float)
    for symbol in traded:
        closes = daily_closes(symbol, period)
        quote = market_data.get_live_price(symbol)
        priced = quote_price(quote)
        quantities: dict[date, float] = defaultdict(float)
        costs: dict[date, float | None] = defaultdict(float)
        held: dict[str, float] = defaultdict(float)  # by broker
        in_fund: dict[str, float] = defaultdict(float)
        fund_changes = []
        for t in sorted(transactions, key=lambda t: (t.traded_on, t.kind != "buy", t.created_at)):
            if t.symbol == symbol:
                # Past prices are in today's shares, so the quantities have to be as well
                quantity = float(t.quantity) * math.prod(
                    float(s.quantity) for s in splits
                    if (s.symbol, s.broker) == (t.symbol, t.broker) and s.traded_on > t.traded_on)
                quantities[t.traded_on] += quantity if t.kind == "buy" else -quantity
                if t.kind == "buy":
                    rate = portfolio.fx.rate(t.currency, t.traded_on)
                    paid = float(t.quantity * t.price + t.fee) * (rate or 0.0)
                    costs[t.traded_on] += paid
                    change = paid / _price_on(world, t.traded_on) if world is not None else 0.0
                    held[t.broker] += quantity
                else:
                    change = -in_fund[t.broker] * min(quantity / held[t.broker], 1.0)
                    held[t.broker] -= quantity
                in_fund[t.broker] += change
                fund_changes.append((t.traded_on, change))
        for sale in portfolio.ledger.sales:
            if sale.symbol == symbol and wanted(symbol, sale.broker):
                costs[sale.sold_on] -= portfolio.fx.cost(sale.lots) or 0.0
        rates = None
        if priced and priced[1] != portfolio.base:
            rates = portfolio.fx.history(priced[1])
        if closes is None or not priced or (priced[1] != portfolio.base and rates is None):
            missing.append(symbol)
            continue
        # The quote tells whether the closes are in hundredths of the currency
        scale = priced[0] / quote["price"]
        prices = closes.reindex(closes.index.union(days)).ffill().bfill().reindex(days) * scale
        if rates is not None:
            prices = prices * rates.reindex(rates.index.union(days)).ffill().bfill().reindex(days)
        value += daily(quantities) * prices
        cost += daily(costs)
        for day, change in fund_changes:
            fund_shares[day] += change
    benchmark = None
    if world is not None and fund_shares:
        benchmark = daily(fund_shares) * world.reindex(world.index.union(days)).ffill().bfill().reindex(days)
    return pd.DataFrame({"value": value, "cost": cost, "benchmark": benchmark}, index=days), missing


def holdings_history(
    portfolio: Portfolio, brokers: set[str] | None = None, symbols: set[str] | None = None, days: int = 365,
) -> tuple[pd.DataFrame, list[str]]:
    """Daily ``value`` that today's holdings had in the past, and the symbols without prices.

    Stands in for ``value_history`` while all purchases are too recent to have a past.
    ``benchmark`` is the value of the first day, had it been in a world fund.
    """
    held: dict[str, float] = defaultdict(float)
    for h in portfolio.holdings:
        if (not brokers or h.brokers[0] in brokers) and (symbols is None or h.symbol in symbols):
            held[h.symbol] += h.quantity
    today = date.today()
    index = pd.date_range(today - timedelta(days=days), today, freq="D")
    period = period_covering(days + 7)
    market_data.warm_up(sorted(held), period=period)

    def on_days(closes: pd.Series) -> pd.Series:
        return closes.reindex(closes.index.union(index)).ffill().bfill().reindex(index)

    value, missing = pd.Series(0.0, index=index), []
    for symbol, quantity in sorted(held.items()):
        closes = _closes_in_base(symbol, period, portfolio.fx)
        if closes is None:
            missing.append(symbol)
        else:
            value += on_days(closes) * quantity
    if len(missing) == len(held):
        return pd.DataFrame(columns=["value", "benchmark"]), missing
    world, benchmark = _closes_in_base(BENCHMARK, period, portfolio.fx), None
    if world is not None:
        world = on_days(world)
        benchmark = world * (value.iloc[0] / world.iloc[0])
    return pd.DataFrame({"value": value, "benchmark": benchmark}, index=index), missing


def unrecorded_splits(portfolio: Portfolio) -> list[tuple[str, str, date, float]]:
    """Symbol, broker, day and ratio of splits that change an open position but were not entered.

    Purchases may have been entered with the numbers from before or after the split.
    Yahoo's past prices are in today's shares: a purchase far above the price of its
    day was entered with the old numbers and needs the split.
    """
    found = []
    for symbol, broker in portfolio.ledger.open_lots:
        trades = [t for t in portfolio.transactions if (t.symbol, t.broker) == (symbol, broker)]
        purchases = [t for t in trades if t.kind == "buy" and t.price]
        recorded = [t.traded_on for t in trades if t.kind == "split"]
        days = (date.today() - min(t.traded_on for t in trades)).days
        period = period_covering(min(days, MAX_HISTORY_DAYS) + 7)
        bars = market_data.get_historical_data(symbol, period=period, interval="1d")
        quote = market_data.get_live_price(symbol)
        priced, closes = quote_price(quote), daily_closes(symbol, period, as_paid=True)
        if bars is None or "Stock Splits" not in bars or not priced or closes is None:
            continue
        native = portfolio.fx.rate(priced[1])
        scale = priced[0] / quote["price"]
        for moment, ratio in bars["Stock Splits"][bars["Stock Splits"] > 0].items():
            day, ratio = moment.date(), float(ratio)
            # Brokers book a split a few days around the official date
            if ratio == 1 or not native or any(abs((entry - day).days) <= 7 for entry in recorded):
                continue
            for t in purchases:
                past = closes[:pd.Timestamp(t.traded_on)]
                rate = portfolio.fx.rate(t.currency, t.traded_on)
                foreign = portfolio.fx.rate(priced[1], t.traded_on)
                if t.traded_on >= day or past.empty or not rate or not foreign:
                    continue
                # Splits that were entered already explain their part of the difference
                known = math.prod(float(s.quantity) for s in trades
                                  if s.kind == "split" and s.traded_on > t.traded_on)
                paid = float(t.price) * rate / foreign / (float(past.iloc[-1]) * scale) / known
                if abs(math.log(paid / ratio)) < abs(math.log(paid)):
                    found.append((symbol, broker, day, ratio))
                    break
    return found
