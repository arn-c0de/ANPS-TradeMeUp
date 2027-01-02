"""What following the suggestions of the Portfolio tab would have brought.

Replays the past day by day, starting with the user's holdings or with money only.
Every decision uses the predictions and closing prices known before that day, and
is executed at the day's real opening price, with fees, spread and taxes. The
results are never stored.
"""
import math
import random
import time
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import cached_property

import pandas as pd

from src.services.market_data import market_data, period_covering
from src.services.portfolio_advice import (
    MAX_IDEAS,
    MIN_MARKET_CAP,
    SIGNAL_MAX_AGE_DAYS,
    Candidate,
    Limits,
    OrderRules,
    Signal,
    advise,
    available_cash,
    combine_predictions,
    first_prediction_time,
    idea_signals,
    link_news,
    load_past_predictions,
)
from src.services.portfolio_ledger import replay
from src.services.portfolio_valuation import (
    BENCHMARK,
    FUND_TYPES,
    CurrencyConverter,
    Holding,
    Portfolio,
    combine_brokers,
    load_portfolio,
    quote_price,
    sector_of,
)

# A price older than this says the security is not traded any more
MAX_PRICE_AGE_DAYS = 10
# An order waits this long for its exchange to open, over holidays and weekends
MAX_ORDER_AGE_DAYS = 5
# Repetitions with randomly dealt signals, and the securities they need to mean something
RANDOM_RUNS = 40
ENOUGH_RANDOM_RUNS = 20  # if they take longer than RANDOM_SECONDS
RANDOM_SECONDS = 15
MIN_RANDOM_SECURITIES = 8
# Few enough to show progress and to fit into the price cache of market_data
_DOWNLOAD_PART = 24
# Trying other settings must not download hundreds of histories again
PRICE_CACHE_SECONDS = 3600
_price_cache: dict[tuple[str, str, str], tuple[float, "Security"]] = {}


class SimulationInputError(ValueError):
    """Settings that cannot be simulated; the message is meant for the user."""


@dataclass(frozen=True)
class SimulationSettings:
    """What to replay. Percentages are in percent, amounts in the base currency."""
    base: str = "EUR"
    days: int | None = None  # back from today; None starts with the first prediction
    own_portfolio: bool = True  # otherwise money only
    as_held_then: bool = False  # what was held at the start, not what is held today
    amount: float | None = None  # total to start with; None keeps the real size
    extra_cash: float = 0.0  # on top
    monthly: float = 0.0  # paid in on the first day of every month
    buy_only: bool = False
    every: int = 5  # weekdays between two decisions
    limits: Limits = Limits()
    rules: OrderRules = OrderRules()
    cost_pct: float = 0.1  # half the spread and slippage, for every order
    tax_pct: float = 0.0  # on realized gains
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None


@dataclass(frozen=True)
class Security:
    """Daily bars by calendar day, in the base currency."""
    symbol: str
    name: str
    sector: str
    asset_type: str | None
    market_cap: float  # in the base currency
    bars: pd.DataFrame

    @cached_property
    def by_day(self) -> dict[pd.Timestamp, dict[str, float]]:
        return self.bars.to_dict("index")

    @cached_property
    def _closes(self) -> tuple[list[pd.Timestamp], list[float]]:
        """Plain lists: the random runs ask for a price many thousand times."""
        return list(self.bars.index), self.bars["Close"].tolist()

    def close_before(self, day: pd.Timestamp) -> float | None:
        """Last close before a day, or None without a recent one."""
        days, closes = self._closes
        index = bisect_left(days, day) - 1
        return closes[index] if index >= 0 and (day - days[index]).days <= MAX_PRICE_AGE_DAYS else None

    def market_cap_before(self, day: pd.Timestamp) -> float:
        """Size of the company at the price before a day; the number of shares counts as unchanged."""
        price, last = self.close_before(day), self._closes[1][-1] if len(self.bars) else 0.0
        return self.market_cap * price / last if price and last > 0 else self.market_cap


@dataclass(frozen=True)
class SimulatedTrade:
    day: date
    symbol: str
    kind: str  # buy or sell
    quantity: float
    price: float  # paid or received per share, including the spread
    amount: float
    fee: float
    reason: str
    gain: float | None = None  # of a sale, before tax


@dataclass(frozen=True)
class _Order:
    symbol: str
    kind: str
    size: float  # shares of a sale; amount of a purchase, or its shares if only whole ones can be bought
    reason: str
    day: pd.Timestamp


@dataclass(frozen=True)
class Variant:
    """The outcome with one setting changed."""
    label: str
    gain_pct: float
    drawdown_pct: float
    trades: int
    costs: float  # fees, spread and taxes


def gain_pct(history: pd.DataFrame, line: str = "simulated") -> float | None:
    """Gain as a share of all money paid in, or None without prices."""
    if history[line].isna().any():
        return None
    return float(history[line].iloc[-1] / history["paid"].iloc[-1] - 1) * 100


def drawdown_pct(history: pd.DataFrame, line: str = "simulated") -> float:
    """Largest loss from a high, as a negative number. Money paid in does not hide a loss."""
    values = history[line]
    growth = (values / (values.shift() + history["paid"].diff())).fillna(1.0).cumprod()
    return float((growth / growth.cummax() - 1).min()) * 100


@dataclass(frozen=True)
class SimulationResult:
    settings: SimulationSettings
    history: pd.DataFrame  # simulated, hold, benchmark and the money paid in, by day
    trades: list[SimulatedTrade]
    positions: dict[str, float]  # value at the end
    gains: dict[str, float]  # by security, after costs and before tax, best first
    random_gains: list[float]  # in percent, with the signals dealt out at random
    variants: list[Variant]
    names: dict[str, str]
    cash: float
    fees: float
    spread: float
    taxes: float
    missing: list[str]  # holdings without the prices needed
    unpriced: int  # other securities with good news but without prices
    not_traded: int  # orders dropped because the exchange stayed closed
    predictions: int
    first_prediction: datetime | None

    def gain_pct(self, line: str = "simulated") -> float | None:
        return gain_pct(self.history, line)

    def beaten_share(self) -> float | None:
        """Share of the random runs that did worse, or None without such runs."""
        if not self.random_gains:
            return None
        return sum(gain < self.gain_pct() for gain in self.random_gains) / len(self.random_gains)

    def drawdown_pct(self, line: str = "simulated") -> float:
        return drawdown_pct(self.history, line)


@dataclass
class _Lot:
    quantity: float
    price: float
    cost: float  # per share, including the fee


@dataclass
class _Account:
    """Money and shares during the simulation; the oldest shares are sold first."""
    settings: SimulationSettings
    cash: float
    lots: dict[str, list[_Lot]] = field(default_factory=dict)
    trades: list[SimulatedTrade] = field(default_factory=list)
    fees: float = 0.0
    spread: float = 0.0
    taxes: float = 0.0
    _year: int = 0
    _taxable: float = 0.0
    _taxed: float = 0.0  # tax already paid for this year

    def quantity(self, symbol: str) -> float:
        return sum(lot.quantity for lot in self.lots.get(symbol, []))

    def entry_price(self, symbol: str) -> float:
        lots = self.lots[symbol]
        return sum(lot.quantity * lot.price for lot in lots) / sum(lot.quantity for lot in lots)

    def buy(self, day: date, symbol: str, size: float, price: float, reason: str) -> None:
        """Buy for the amount ``size``, or ``size`` shares if only whole ones can be bought."""
        fee = self.settings.rules.fee
        paid = price * (1 + self.settings.cost_pct / 100)
        affordable = (self.cash - fee) / paid
        if self.settings.rules.whole_shares:
            quantity = min(size, math.floor(affordable + 1e-9))
        else:
            quantity = min(size / paid, affordable)
        # The cash may have shrunk since the decision, e.g. by a higher opening price
        if quantity * paid <= fee:
            return
        self.cash -= quantity * paid + fee
        self.fees += fee
        self.spread += quantity * (paid - price)
        self.lots.setdefault(symbol, []).append(_Lot(quantity, paid, paid + fee / quantity))
        self.trades.append(SimulatedTrade(day, symbol, "buy", quantity, paid, quantity * paid, fee, reason))

    def sell(self, day: date, symbol: str, quantity: float, price: float, reason: str) -> None:
        held = self.quantity(symbol)
        # A remainder worth less than a cent is no position
        quantity = held if (held - quantity) * price < 0.01 else quantity
        fee = self.settings.rules.fee
        received = price * (1 - self.settings.cost_pct / 100)
        if quantity <= 0 or quantity * received <= fee:
            return
        cost, left, lots = 0.0, quantity, self.lots[symbol]
        while left > 0 and lots:
            used = min(lots[0].quantity, left)
            cost += used * lots[0].cost
            lots[0].quantity -= used
            left -= used
            if lots[0].quantity <= 0:
                lots.pop(0)
        if quantity == held or not lots:
            del self.lots[symbol]
        gain = quantity * received - fee - cost
        self.cash += quantity * received - fee
        self.fees += fee
        self.spread += quantity * (price - received)
        self._tax(day.year, gain)
        self.trades.append(SimulatedTrade(
            day, symbol, "sell", quantity, received, quantity * received, fee, reason, gain))

    def _tax(self, year: int, gain: float) -> None:
        """Settle the tax at once, as German banks do: a later loss gives some of it back."""
        if year != self._year:
            self._year, self._taxable, self._taxed = year, min(self._taxable, 0.0), 0.0
        self._taxable += gain
        due = max(self._taxable, 0.0) * self.settings.tax_pct / 100
        self.cash -= due - self._taxed
        self.taxes += due - self._taxed
        self._taxed = due


def decision_days(start: date, end: date, every: int) -> list[pd.Timestamp]:
    """Every n-th weekday, beginning with the first one."""
    return list(pd.date_range(start, end, freq="B")[::max(every, 1)])


def signals_on(predictions: list, times: list[datetime], day: pd.Timestamp) -> dict[str, Signal]:
    """Signals from the predictions that existed when a day began (UTC)."""
    as_of = day.to_pydatetime().replace(tzinfo=UTC)
    first = bisect_left(times, as_of - timedelta(days=SIGNAL_MAX_AGE_DAYS))
    return combine_predictions(reversed(predictions[first:bisect_left(times, as_of)]), as_of)


def run(
    settings: SimulationSettings, start: date, end: date, cash: float,
    positions: Iterable[tuple[Holding, float]], securities: dict[str, Security],
    signals: dict[pd.Timestamp, dict[str, Signal]], world: pd.Series | None,
) -> tuple[pd.DataFrame, _Account, int]:
    """Replay the days; ``signals`` has an entry for every day with a decision.

    Returns the values by day, the account at the end and the number of orders
    that were dropped because the security was not traded for too long.
    """
    account = _Account(settings, cash)
    templates: dict[str, Holding] = {}
    first_day, not_traded = pd.Timestamp(start), 0
    waiting: list[_Order] = []
    for holding, quantity in positions:
        price = securities[holding.symbol].close_before(first_day)
        account.lots[holding.symbol] = [_Lot(quantity, price, price)]
        templates[holding.symbol] = holding
    held_at_start = {symbol: account.quantity(symbol) for symbol in account.lots}

    # The last known price of everything that was ever held
    last = {symbol: securities[symbol].close_before(first_day) for symbol in held_at_start}
    rows = {first_day - timedelta(days=1): dict.fromkeys(
        ("simulated", "hold", "paid"), cash + sum(q * last[s] for s, q in held_at_start.items()))}
    paid = rows[first_day - timedelta(days=1)]["paid"]

    for day in pd.date_range(start, end, freq="D"):
        if day.day == 1 and settings.monthly:
            account.cash += settings.monthly
            cash += settings.monthly
            paid += settings.monthly
        if day in signals:
            # A new decision replaces what is left of the one before
            not_traded += len(waiting)
            waiting = _decide(account, day, signals[day], securities, templates, settings)
        remaining = []
        for order in waiting:
            if bar := securities[order.symbol].by_day.get(day):
                _execute(account, day.date(), order, bar["Open"], securities, templates)
            elif (day - order.day).days < MAX_ORDER_AGE_DAYS:
                remaining.append(order)
            else:
                not_traded += 1
        waiting = remaining
        for symbol in list(account.lots):
            if bar := securities[symbol].by_day.get(day):
                _leave(account, day.date(), symbol, bar, settings)
        for symbol in {*last, *account.lots}:
            if bar := securities[symbol].by_day.get(day):
                last[symbol] = bar["Close"]
        rows[day] = {
            "simulated": account.cash + sum(account.quantity(s) * last[s] for s in account.lots),
            "hold": cash + sum(q * last[s] for s, q in held_at_start.items()),
            "paid": paid,
        }
    history = pd.DataFrame.from_dict(rows, orient="index")
    history["benchmark"] = float("nan")
    if world is not None:
        fund = world.reindex(world.index.union(history.index)).ffill().reindex(history.index)
        # A payment buys at the close before it, which the others can invest it after
        bought = history["paid"].diff().fillna(history["paid"]) / fund.shift().fillna(fund)
        history["benchmark"] = bought.cumsum() * fund
    return history, account, not_traded


def _decide(
    account: _Account, day: pd.Timestamp, signals: dict[str, Signal], securities: dict[str, Security],
    templates: dict[str, Holding], settings: SimulationSettings,
) -> list[_Order]:
    """Orders that follow from what was known before ``day``, sales first."""
    holdings = []
    for symbol in account.lots:
        quantity, price = account.quantity(symbol), securities[symbol].close_before(day)
        holdings.append(replace(templates[symbol], quantity=quantity, price=price,
                                value=quantity * price if price else None))
    holdings = link_news(holdings, signals)
    ideas = []
    for signal in idea_signals(signals, holdings)[:3 * MAX_IDEAS]:
        security = securities.get(signal.entity_id)
        price = security.close_before(day) if security else None
        # Today's size would leave out what has fallen since, and buy what was too small then
        if price and not 0 < security.market_cap_before(day) < MIN_MARKET_CAP:
            ideas.append(Candidate(signal.entity_id, security.sector, security.asset_type in FUND_TYPES,
                                   signal, price=price))
    budget = max(account.cash, 0.0)
    capital = sum(h.value or 0.0 for h in holdings) + max(account.cash, 0.0)
    advice, orders = advise(holdings, signals, ideas[:MAX_IDEAS], budget, settings.limits, settings.rules, capital)

    purchases = {symbol: (amount, "Good news") for symbol, amount in orders.items()}
    sales = []
    for item in advice:
        symbol = item.holding.symbol
        if item.action == "buy":
            purchases[symbol] = (item.amount, "Good news")
        elif item.action in ("reduce", "overweight") and not settings.buy_only:
            quantity = item.amount / item.holding.price
            if settings.rules.whole_shares:
                quantity = min(math.ceil(quantity - 1e-9), item.holding.quantity)
            sales.append(_Order(symbol, "sell", quantity,
                                "Bad news" if item.action == "reduce" else "Above the limit", day))
    if settings.rules.whole_shares:
        # As a number of shares: the amount at the last close buys one less after the spread
        purchases = {symbol: (round(amount / securities[symbol].close_before(day)), reason)
                     for symbol, (amount, reason) in purchases.items()}
    return sales + [_Order(symbol, "buy", size, reason, day) for symbol, (size, reason) in purchases.items()]


def _execute(account: _Account, day: date, order: _Order, price: float,
             securities: dict[str, Security], templates: dict[str, Holding]) -> None:
    if order.kind == "sell":
        # A stop loss may have sold shares while the order waited
        account.sell(day, order.symbol, min(order.size, account.quantity(order.symbol)), price, order.reason)
        return
    account.buy(day, order.symbol, order.size, price, order.reason)
    security = securities[order.symbol]
    templates.setdefault(order.symbol, Holding(
        order.symbol, security.name, (), security.sector, security.asset_type, order.symbol, 0.0, day, None))


def _leave(account: _Account, day: date, symbol: str, bar: dict, settings: SimulationSettings) -> None:
    """Sell at the stop loss or take profit. If a day reached both, assume the loss.

    A price that opens beyond the level is traded at the opening, not at the level.
    """
    entry = account.entry_price(symbol)
    if settings.stop_loss_pct:
        level = entry * (1 - settings.stop_loss_pct / 100)
        if bar["Low"] <= level:
            account.sell(day, symbol, account.quantity(symbol), min(level, bar["Open"]), "Stop loss")
            return
    if settings.take_profit_pct:
        level = entry * (1 + settings.take_profit_pct / 100)
        if bar["High"] >= level:
            account.sell(day, symbol, account.quantity(symbol), max(level, bar["Open"]), "Take profit")


def alternatives(settings: SimulationSettings) -> dict[str, SimulationSettings]:
    """The settings with one thing changed each."""
    changes = {
        "Decide every week": {"every": 5}, "Decide every 2 weeks": {"every": 10}, "Decide every 4 weeks": {"every": 20},
        "Buy and sell": {"buy_only": False}, "Only buy": {"buy_only": True},
        "No stop loss": {"stop_loss_pct": None}, "Stop loss 10%": {"stop_loss_pct": 10.0},
        "Half the limit per stock": {"limits": replace(settings.limits, position=settings.limits.position / 2)},
        "Without fee, spread and tax": {
            "rules": replace(settings.rules, fee=0.0), "cost_pct": 0.0, "tax_pct": 0.0},
    }
    changed = {label: replace(settings, **change) for label, change in changes.items()}
    return {label: other for label, other in changed.items() if other != settings}


def shuffled(signals: dict[pd.Timestamp, dict[str, Signal]], tradable: Iterable[str],
             rng: random.Random) -> dict[pd.Timestamp, dict[str, Signal]]:
    """The same signals, but each security gets those of another one for the whole time."""
    names = {s.entity_id: s.name for daily in signals.values() for s in daily.values()}
    pool = sorted(names.keys() & set(tradable))
    dealt = dict(zip(rng.sample(pool, len(pool)), pool, strict=True))
    return {day: {dealt[entity]: replace(signal, entity_id=dealt[entity], name=names[dealt[entity]])
                  for entity, signal in daily.items() if entity in dealt}
            for day, daily in signals.items()}


def gains_by_security(start_values: dict[str, float], end_values: dict[str, float],
                      trades: Iterable[SimulatedTrade]) -> dict[str, float]:
    """What each security earned after costs and before tax, best first."""
    gains: dict[str, float] = defaultdict(float)
    for symbol, value in end_values.items():
        gains[symbol] += value
    for symbol, value in start_values.items():
        gains[symbol] -= value
    for trade in trades:
        gains[trade.symbol] += (trade.amount if trade.kind == "sell" else -trade.amount) - trade.fee
    return dict(sorted(gains.items(), key=lambda item: -item[1]))


def holdings_on(portfolio: Portfolio, day: date) -> list[Holding]:
    """What was held when a day began, in today's shares as all past prices are."""
    ledger = replay(t for t in portfolio.transactions if t.traded_on < day)
    later = [t for t in portfolio.transactions if t.kind == "split" and t.traded_on >= day]
    holdings = []
    for (symbol, broker), lots in ledger.open_lots.items():
        asset = portfolio.assets[symbol]
        ratio = math.prod(float(t.quantity) for t in later if (t.symbol, t.broker) == (symbol, broker))
        holdings.append(Holding(
            symbol, asset.name, (broker,), sector_of(asset.asset_type, asset.sector), asset.asset_type,
            asset.prediction_ticker or symbol, float(sum(lot.quantity for lot in lots)) * ratio,
            min(lot.bought_on for lot in lots), None))
    return combine_brokers(holdings)


def _load_securities(
    symbols: Iterable[str], period: str, fx: CurrencyConverter, report: Callable[[int, int], None],
) -> dict[str, Security]:
    """Real prices of the symbols; those without prices or exchange rate are left out.

    ``report`` is told how many of how many symbols are done.
    """
    wanted, now = set(symbols), time.monotonic()
    for key in [key for key, (loaded_at, _) in _price_cache.items() if now - loaded_at > PRICE_CACHE_SECONDS]:
        _price_cache.pop(key, None)
    loaded = {symbol: _price_cache[symbol, period, fx.base][1] for symbol in wanted
              if (symbol, period, fx.base) in _price_cache}
    known, symbols = len(loaded), sorted(wanted - loaded.keys())
    for start in range(0, len(symbols), _DOWNLOAD_PART):
        report(known + start, len(wanted))
        part = symbols[start:start + _DOWNLOAD_PART]
        market_data.warm_up(part, period=period)
        for symbol in part:
            quote = market_data.get_live_price(symbol)
            priced = quote_price(quote)
            bars = market_data.get_historical_data(symbol, period=period) if priced else None
            if bars is None or not {"Open", "High", "Low", "Close"} <= set(bars):
                continue
            bars = bars[["Open", "High", "Low", "Close"]].dropna()
            bars = bars[(bars > 0).all(axis=1)]
            bars.index = pd.DatetimeIndex(bars.index).tz_localize(None).normalize().as_unit("ns")
            bars = bars[~bars.index.duplicated(keep="last")].sort_index() * (priced[0] / quote["price"])
            market_cap = quote.get("market_cap") or 0.0
            if priced[1] != fx.base:
                rates = fx.history(priced[1])
                if rates is None:
                    continue
                bars = bars.mul(rates.reindex(rates.index.union(bars.index)).ffill().bfill()
                                .reindex(bars.index), axis=0)
                market_cap *= float(rates.iloc[-1])
            if not bars.empty:
                kind = quote.get("asset_type")
                loaded[symbol] = Security(symbol, quote.get("name") or symbol, sector_of(kind, quote.get("sector")),
                                          kind, market_cap, bars)
                _price_cache[symbol, period, fx.base] = (now, loaded[symbol])
    return loaded


def simulate(
    settings: SimulationSettings, today: date | None = None,
    load_prices: Callable[..., dict[str, Security]] = _load_securities,
    report: Callable[[int, int], None] = lambda done, total: None,
) -> SimulationResult:
    """Replay the stored predictions on real prices until today.

    Raises:
        SimulationInputError: If there is nothing to simulate with these settings.
    """
    if not settings.own_portfolio and not (settings.amount or 0) + settings.extra_cash > 0:
        raise SimulationInputError("Enter the amount to start with.")
    today = today or date.today()
    first = first_prediction_time()
    if settings.days:
        start = today - timedelta(days=settings.days)
    elif first:
        start = min(first.date() + timedelta(days=1), today - timedelta(days=1))
    else:
        raise SimulationInputError("There are no predictions yet. Choose a fixed period to see your holdings only.")

    holdings, cash, fx = [], 0.0, CurrencyConverter(settings.base)
    if settings.own_portfolio:
        portfolio = load_portfolio(settings.base)
        holdings, cash, fx = combine_brokers(portfolio.holdings), available_cash(portfolio), portfolio.fx
        if settings.as_held_then:
            holdings = holdings_on(portfolio, start)
            if not holdings:
                raise SimulationInputError(
                    f"Your trades show no holdings on {start}. Choose a shorter period, or start with today's "
                    "holdings. Trades from a pasted list may still need their real dates.")
        if not holdings and not cash:
            raise SimulationInputError("Your portfolio is empty. Add trades in the Portfolio tab, or start with money.")

    predictions = load_past_predictions(
        datetime(start.year, start.month, start.day, tzinfo=UTC) - timedelta(days=SIGNAL_MAX_AGE_DAYS))
    predictions.reverse()  # oldest first
    times = [prediction.created_at for prediction in predictions]
    # Also those that only the alternatives need
    every_signal = {day: signals_on(predictions, times, day) for every in {settings.every, 5}
                    for day in decision_days(start, today, every)}
    signals = {day: every_signal[day] for day in decision_days(start, today, settings.every)}
    wanted = {h.symbol for h in holdings} | {BENCHMARK}
    for daily in every_signal.values():
        wanted.update(s.entity_id for s in idea_signals(daily, link_news(holdings, daily))[:3 * MAX_IDEAS])
    period = period_covering((today - start).days + MAX_PRICE_AGE_DAYS + 7)
    securities = load_prices(wanted, period, fx, report)
    report(len(wanted), len(wanted))

    first_day = pd.Timestamp(start)
    at_start = {h.symbol: securities[h.symbol].close_before(first_day) for h in holdings if h.symbol in securities}
    known = [h for h in holdings if at_start.get(h.symbol)]
    missing = [h.symbol for h in holdings if not at_start.get(h.symbol)]
    factor = 1.0
    if settings.own_portfolio:
        total = cash + sum(h.quantity * at_start[h.symbol] for h in known)
        if not total:
            raise SimulationInputError("None of your holdings has prices for this period.")
        if settings.amount:
            factor = settings.amount / total
        cash *= factor
    else:
        cash = settings.amount or 0.0
    cash += settings.extra_cash
    positions = [(h, h.quantity * factor) for h in known]
    world = securities.get(BENCHMARK)
    history, account, not_traded = run(
        settings, start, today, cash, positions, securities, signals,
        world.bars["Close"] if world and world.close_before(first_day) else None,
    )
    variants = []
    if account.trades:
        for label, other in alternatives(settings).items():
            frame, changed, _ = run(other, start, today, cash, positions, securities, {
                day: every_signal[day] for day in decision_days(start, today, other.every)}, None)
            variants.append(Variant(label, gain_pct(frame), drawdown_pct(frame), len(changed.trades),
                                    changed.fees + changed.spread + changed.taxes))
    tradable = set(securities) | {h.prediction_ticker for daily in signals.values() for h in link_news(known, daily)}
    pool = tradable & {entity for daily in signals.values() for entity in daily}
    random_gains = []
    if account.trades and len(pool) >= MIN_RANDOM_SECURITIES:
        rng = random.Random(1)  # the same settings give the same answer
        began = time.monotonic()
        for number in range(RANDOM_RUNS):
            if number >= ENOUGH_RANDOM_RUNS and time.monotonic() - began > RANDOM_SECONDS:
                break
            frame, _, _ = run(settings, start, today, cash, positions, securities,
                              shuffled(signals, tradable, rng), None)
            random_gains.append(gain_pct(frame))
    values: dict[str, float] = defaultdict(float)
    for symbol in account.lots:
        values[symbol] = account.quantity(symbol) * float(securities[symbol].bars["Close"].iloc[-1])
    return SimulationResult(
        settings, history, account.trades, dict(sorted(values.items(), key=lambda item: -item[1])),
        gains_by_security({h.symbol: quantity * at_start[h.symbol] for h, quantity in positions}, values,
                          account.trades), sorted(random_gains), variants,
        {symbol: security.name for symbol, security in securities.items()} | {h.symbol: h.name for h in holdings},
        account.cash, account.fees, account.spread, account.taxes, missing,
        len(wanted - securities.keys() - {h.symbol for h in holdings} - {BENCHMARK}), not_traded, len(predictions), first,
    )
