"""Trade tab: collects the suggestions of all parts of the system.

The money is given out once: first to the purchases from the news, then to the steps for
low prices, and what is left to day trades. Contains portfolio data, so nothing here may
be cached outside of the process or logged.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

from src.gui.tabs.portfolio.advice import _advice_reasons
from src.gui.tabs.portfolio.crisis import emergency_active
from src.gui.tabs.portfolio.entry import steps_due
from src.gui.tabs.strategies import latest_results, latest_signals
from src.gui.utils.time_format import local_time
from src.models.database import get_scoped_session
from src.services.day_trading import (
    DAY_HORIZONS,
    DayTrade,
    find_day_trades,
    load_day_signals,
    size_day_trades,
    trading_session,
)
from src.services.market_entry import MARKETS
from src.services.portfolio_advice import (
    BUY_SCORE,
    DEFAULT_SIGMA_PCT,
    MIN_SCORED,
    REDUCE_SCORE,
    HitRate,
    Limits,
    OrderRules,
    Plan,
    Signal,
    judged_from,
    load_activity,
    load_evidence,
    make_plan,
    signals_fail,
    signals_unproven,
    unbooked_money,
)
from src.services.portfolio_crisis import crisis_plan
from src.services.portfolio_ledger import DAY_TRADE_NOTE
from src.services.portfolio_valuation import Holding, Portfolio
from src.strategies.catalog import load_strategies
from src.strategies.outlook import next_session
from src.strategies.schedule import session_hours
from src.strategies.universe import company_names

BUY, SELL, SHORT = "buy", "sell", "short"
_NEWS_HOLD = "For 5 to 20 sessions, as far as the predictions reach. Sell earlier if it appears here as a sale."
_FUND_HOLD = "For years. The steps are meant for long-term money."
_PROVEN, _DISPROVEN = "better than the market", "worse than the market"
_EVIDENCE_POINTS = {"supported": 3, "mixed": 2, "weak": 1, "none": 0}


@dataclass(frozen=True)
class Order:
    """One thing to do, with an amount in the base currency."""
    action: str  # BUY or SELL
    symbol: str
    name: str
    amount: float
    source: str
    reasons: tuple[str, ...]
    price: float | None = None  # of one share, in the base currency
    signal: Signal | None = None
    alias: str | None = None  # the ticker its news use
    brokers: tuple[str, ...] = ()
    hold: str = ""  # how long a purchase is meant to last
    is_index: bool = False  # stands for any fund on it, so there is nothing to record yet


@dataclass(frozen=True)
class StockSignal:
    """What the rules of the strategies say about one stock."""
    symbol: str
    name: str
    action: str  # BUY or SHORT
    strategies: tuple[str, ...]
    against: tuple[str, ...]  # rules that say the opposite
    proven: tuple[str, ...]  # of the strategies, those that beat the average in our test
    news: str | None  # BUY, SHORT or "flat" by the news predictions, None without any
    most: float = 0.0  # largest sensible amount


@dataclass(frozen=True)
class OpenDayTrade:
    """Shares bought for one session at one broker, and not sold again."""
    symbol: str
    name: str
    broker: str
    quantity: float
    session: date  # in which they were to be sold
    price: float | None  # now, in the base currency
    gain_pct: float | None


@dataclass(frozen=True)
class Board:
    session: date
    plan: Plan
    emergency: bool
    orders: list[Order]
    day_trades: list[DayTrade]
    day_hits: HitRate
    stocks: list[StockSignal]
    left_out: list[str]  # strategies that did worse than the average in our test
    signals: dict | None  # the last check of the rules
    money_left: float
    activity: tuple[int, datetime | None]
    done: list  # purchases and sales recorded with today's date
    open_day_trades: list[OpenDayTrade]
    unbooked: float  # change of the cash by trades since its balance was entered
    fixed_money: bool  # the user named the money to invest, so trades do not reduce it
    evidence: dict = field(default_factory=dict)
    judged: date | None = None  # when enough predictions have ended
    day_judged: date | None = None

    @property
    def day_failing(self) -> bool:
        return signals_fail(*self.day_hits)

    @property
    def day_unproven(self) -> bool:
        return signals_unproven(*self.day_hits)

    def planned(self, symbol: str) -> str | None:
        """Whether the orders already buy or sell a security."""
        return next((order.action for order in self.orders if symbol in (order.symbol, order.alias)), None)

    @property
    def proceeds(self) -> float:
        """What the sales bring in. It is not given out, as they have to be done first."""
        return sum(order.amount for order in self.orders if order.action == SELL)

    @property
    def fresh(self) -> bool:
        """Whether the signals of the rules are meant for this session."""
        return bool(self.signals) and date.fromisoformat(self.signals["trade_on"]) >= self.session


def open_day_trades(plan: Plan) -> list[OpenDayTrade]:
    return find_open_day_trades(plan.portfolio, plan.holdings)


def find_open_day_trades(portfolio: Portfolio, holdings: list[Holding]) -> list[OpenDayTrade]:
    """Purchases marked as day trades, less what was sold of the security there since; oldest first."""
    groups = defaultdict(list)
    # As in the ledger: splits come first, and purchases of a day before its sales, whatever was entered first
    order = {"split": 0, "buy": 1}
    for trade in sorted(portfolio.transactions, key=lambda t: (t.traded_on, order.get(t.kind, 2), t.created_at)):
        marked = trade.kind == "buy" and (trade.note or "").strip().casefold().startswith(DAY_TRADE_NOTE.casefold())
        key = trade.symbol, trade.broker
        if marked:
            groups[key].append([trade, float(trade.quantity), float(trade.price)])
        elif trade.kind == "split":
            for entry in groups.get(key, []):
                entry[1] *= float(trade.quantity)
                entry[2] /= float(trade.quantity)
        elif trade.kind == "sell":
            sold = float(trade.quantity)
            for entry in groups.get(key, []):
                part = min(entry[1], sold)
                entry[1] -= part
                sold -= part
    held = {holding.symbol: holding for holding in holdings}
    found = []
    for (symbol, broker), entries in groups.items():
        entries = [entry for entry in entries if entry[1] > 1e-9]
        holding = held.get(symbol)
        if holding is None or not entries:
            continue
        shares = sum(part for _, part, _ in entries)
        cost = sum(part * paid * (portfolio.fx.rate(trade.currency) or 0.0) for trade, part, paid in entries)
        price = holding.value / holding.quantity if holding.value else None
        day = entries[0][0].traded_on
        found.append(OpenDayTrade(symbol, holding.name, broker, shares, day if session_hours(day) else next_session(day).date(),
                                  price, (price * shares / cost - 1) * 100 if price and cost else None))
    return sorted(found, key=lambda item: (item.session, item.symbol))


def _sales(plan: Plan, emergency: bool, needed: float | None) -> list[Order]:
    if emergency:
        return [Order(SELL, s.holding.symbol, s.holding.name, s.amount, "Emergency mode", s.details,
                      s.holding.value / s.holding.quantity, s.signal, s.holding.prediction_ticker, s.holding.brokers)
                for s in crisis_plan(plan, needed).sales]
    sources = {"reduce": "Bad news", "overweight": "Above your limit"}
    return sorted((_from_advice(item, plan, SELL, sources[item.action])
                   for item in plan.advice if item.action in sources), key=lambda order: -order.amount)


def _from_advice(item, plan: Plan, action: str, source: str) -> Order:
    holding = item.holding
    return Order(action, holding.symbol, holding.name, item.amount, source, tuple(_advice_reasons(item, plan)),
                 holding.value / holding.quantity, item.signal, holding.prediction_ticker, holding.brokers,
                 _NEWS_HOLD if action == BUY else "")


def _purchases(plan: Plan) -> list[Order]:
    more = [_from_advice(item, plan, BUY, "Good news, you hold it") for item in plan.advice if item.action == "buy"]
    new = [Order(BUY, idea.symbol, idea.signal.name, plan.orders[idea.symbol], "Good news, new", (
        "You do not hold it, and its news signal is among the strongest compared with how much its price usually "
        "moves.",), idea.price, idea.signal, hold=_NEWS_HOLD) for idea in plan.ideas if idea.symbol in plan.orders]
    return sorted(more + new, key=lambda order: -order.amount)


def _index_order(symbol: str, due: float, left: float, rules: OrderRules) -> Order | None:
    """The purchase of a fund at low prices, if the stocks left enough money for it."""
    amount = min(due, left - rules.fee)
    if amount < rules.smallest:
        return None
    reasons = ["The market is far enough below its high. The card Buying at low prices in the Portfolio tab shows the "
               "steps and what they brought in the past."]
    if amount < due:
        reasons.append("More is due, but the purchases above use part of your money.")
    return Order(BUY, symbol, f"Any fund on the {MARKETS[symbol].name}", amount, "Low prices", tuple(reasons), hold=_FUND_HOLD,
                 is_index=True)


def _direction(signal: Signal | None) -> str | None:
    if signal is None:
        return None
    return BUY if signal.score >= BUY_SCORE else SHORT if signal.score <= REDUCE_SCORE else "flat"


def combine_strategies(rows: dict[str, dict], results: dict[str, dict], signals: dict[str, Signal],
                       names: dict[str, str]) -> tuple[list[StockSignal], list[str]]:
    """Signals of the rules by stock, best founded first, and the strategies left out."""
    strategies = load_strategies()
    verdicts = {name: results.get(name, {}).get("alone", {}).get("verdict") for name in rows}
    left_out = [name for name, row in rows.items()
                if name in strategies and verdicts[name] == _DISPROVEN and (row["buy"] or row["short"])]
    votes: dict[str, dict[str, list[str]]] = defaultdict(lambda: {BUY: [], SHORT: []})
    for name, row in rows.items():
        if name in strategies and verdicts[name] != _DISPROVEN:
            for action in (BUY, SHORT):
                for symbol in row[action]:
                    votes[symbol][action].append(name)

    def weight(ids: list[str]) -> tuple[int, int]:
        return (sum(verdicts[i] == _PROVEN for i in ids), sum(_EVIDENCE_POINTS[strategies[i].evidence] for i in ids))

    found = []
    for symbol, sides in votes.items():
        action = BUY if weight(sides[BUY]) >= weight(sides[SHORT]) else SHORT
        chosen, against = sides[action], sides[SHORT if action == BUY else BUY]
        found.append((len(against) > 0, *(-part for part in weight(chosen)), symbol, StockSignal(
            symbol, names.get(symbol, symbol), action, tuple(chosen), tuple(against),
            tuple(i for i in chosen if verdicts[i] == _PROVEN), _direction(signals.get(symbol)))))
    return [item[-1] for item in sorted(found, key=lambda item: item[:-1])], left_out


def _most(stock: StockSignal, plan: Plan, money: float, skip: set) -> float:
    """Largest amount within the limits. Only for purchases by a rule that worked in our test, and undisputed."""
    if stock.action != BUY or not stock.proven or stock.against or stock.news == SHORT or stock.symbol in skip:
        return 0.0
    signal = plan.signals.get(stock.symbol)
    sigma = max(signal.sigma_pct if signal else DEFAULT_SIGMA_PCT, 1.0) / 100
    held = sum(h.worth for h in plan.holdings if stock.symbol in (h.symbol, h.prediction_ticker))
    amount = min(min(plan.limits.position, plan.limits.risk / sigma) * plan.capital - held, money - plan.rules.fee)
    return amount if amount >= plan.rules.smallest else 0.0


def load_board(now: datetime, base: str, budget: float | None, limits: Limits, rules: OrderRules,
               mode: str | None, market: str, needed: float | None, day_risk: float) -> Board:
    session, emergency = trading_session(now), emergency_active(mode)
    today = local_time(now).date()
    plan = make_plan(base, budget, limits, rules, emergency, today=today, reserve=needed)
    with get_scoped_session() as db:
        day_signals, day_hits = load_day_signals(db, session)
        activity = load_activity(db)
        judged = judged_from(db, plan.hit_count) if plan.hit_count < MIN_SCORED else None
        day_judged = judged_from(db, day_hits.count, DAY_HORIZONS) if day_hits.count < MIN_SCORED else None

    orders = _sales(plan, emergency, needed) + _purchases(plan)
    # The plan sets its own budget to zero while it suggests no purchases; the money is still there
    free = max(plan.cash - max(needed or 0.0, 0.0), 0.0) if budget is None else max(budget, 0.0)
    left = max(free - plan.spent - plan.fees, 0.0)
    if fund := _index_order(market, steps_due(market, plan.portfolio, free, None), left, rules):
        orders.append(fund)
        left -= fund.amount + rules.fee
    to_sell = {symbol for order in orders if order.action == SELL for symbol in (order.symbol, order.alias)}
    unsold = open_day_trades(plan)
    skip = to_sell | plan.bought | {item.symbol for item in unsold}
    skip |= {holding.prediction_ticker for holding in plan.holdings if holding.symbol in skip}  # SAP for SAP.DE
    trades = find_day_trades(day_signals.values(), plan.portfolio.fx)
    if not signals_unproven(*day_hits) and not emergency:
        trades = size_day_trades(trades, plan.capital, left, day_risk, limits, rules, free, skip)
        left -= sum(trade.amount + rules.fee for trade in trades if trade.amount)

    found = latest_signals()
    stocks, left_out = [], []
    if found and date.fromisoformat(found["trade_on"]) >= session:
        stocks, left_out = combine_strategies(found["rows"], latest_results(), plan.signals, company_names())
        if not emergency:
            stocks = [StockSignal(**{**vars(stock), "most": _most(stock, plan, free, skip)}) for stock in stocks]

    shown = {order.signal.entity_id: order.signal for order in orders if order.signal}
    with get_scoped_session() as db:
        evidence = load_evidence(db, shown.values())
        day_evidence = load_evidence(db, [trade.signal for trade in trades])
    return Board(session, plan, emergency, orders, trades, day_hits, stocks, left_out, found, max(round(left, 2), 0.0), activity,
                 [t for t in plan.portfolio.transactions
                  if t.kind in ("buy", "sell") and t.traded_on == today],
                 unsold,
                 unbooked_money(plan.portfolio), budget is not None,
                 {"orders": evidence, "day": day_evidence}, judged, day_judged)
