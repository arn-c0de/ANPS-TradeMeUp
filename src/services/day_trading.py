"""Day trades for one session: from the predictions for one day, with a stop and a size.

The portfolio suggestions leave these predictions out, as one day is no reason to change
a portfolio. They are judged by their own hit rate. Nothing is ordered anywhere.
"""
import math
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from src.services.horizon_outcomes import HORIZON_SESSIONS
from src.services.market_data import market_data
from src.services.portfolio_advice import (
    BUY_SCORE,
    MIN_MARKET_CAP,
    REDUCE_SCORE,
    HitRate,
    Limits,
    OrderRules,
    Signal,
    _tradable,
    load_hit_rate,
    load_signals,
)
from src.services.portfolio_valuation import CurrencyConverter, quote_price
from src.strategies.outlook import next_session, sessions
from src.strategies.schedule import session_hours

DAY_HORIZONS = ("1d",)
DAY_RISK = 0.005  # of the capital, lost if the stop is reached
MAX_DAY_TRADES = 10
# Spread, slippage and market impact of opening and closing a liquid stock, in percent: the values
# for usual days in config/simulation_params.json. The fees of the broker come on top.
DAY_COST_PCT = 0.19


@dataclass(frozen=True)
class DayTrade:
    signal: Signal
    short: bool
    move_pct: float  # usual move in one session, and the distance of the stop
    price: float
    currency: str
    base_price: float | None  # in the base currency
    amount: float = 0.0  # in the base currency; 0 without a suggestion
    instead: float = 0.0  # amount if the money went here and not to other purchases; only without an amount

    @property
    def gain_pct(self) -> float:
        """Expected gain of the trade in percent, before costs; negative if the forecast contradicts the direction."""
        return -self.signal.expected_return_pct if self.short else self.signal.expected_return_pct

    def net_pct(self, rules: OrderRules) -> float:
        """Expected gain in percent after the costs."""
        size = self.amount or self.instead
        return self.gain_pct - DAY_COST_PCT - (200 * rules.fee / size if size else 0.0)

    @property
    def stop(self) -> float:
        return self.price * (1 + (self.move_pct if self.short else -self.move_pct) / 100)

    @property
    def loss(self) -> float:
        """What is lost if the stop is reached, without costs or a jump of the price."""
        return (self.amount or self.instead) * self.move_pct / 100


def trading_session(now: datetime) -> date:
    """The running session in New York, or else the next one."""
    day = now.astimezone(ZoneInfo("America/New_York")).date()
    hours = session_hours(day)
    return day if hours and now < hours[1] else next_session(day).date()


def last_close(session: date) -> datetime:
    """Close of the session before; news since then are not in its prices."""
    before = sessions(session - timedelta(days=14), session - timedelta(days=1))[-1]
    return session_hours(before.date())[1]


def load_day_signals(db: Session, session: date) -> tuple[dict[str, Signal], HitRate]:
    """One-day signals since the last close, and how good such predictions were lately."""
    return load_signals(db, DAY_HORIZONS, last_close(session)), HitRate(*load_hit_rate(db, DAY_HORIZONS))


def find_day_trades(signals: Iterable[Signal], fx: CurrencyConverter) -> list[DayTrade]:
    """The clearest signals compared with the usual move, in both directions, with current prices."""
    ranked = sorted((s for s in signals if s.score >= BUY_SCORE or s.score <= REDUCE_SCORE),
                    key=lambda s: (-abs(s.score) / max(s.sigma_pct, 1.0), s.entity_id))[:3 * MAX_DAY_TRADES]
    quotes = market_data.get_multiple_quotes([signal.entity_id for signal in ranked]) if ranked else {}
    trades = []
    for signal in ranked:
        quote = quotes.get(signal.entity_id)
        priced = quote_price(quote)
        if priced is None:
            continue
        price, currency = priced
        rate = fx.rate(currency)
        if 0 < (quote.get("market_cap") or 0) * (rate or 1.0) < MIN_MARKET_CAP:
            continue
        # Signals state the move over 20 sessions
        move = signal.sigma_pct / math.sqrt(HORIZON_SESSIONS["20d"])
        trades.append(DayTrade(signal, signal.score < 0, move, price, currency, price * rate if rate else None))
    # What costs more than it brings comes last
    return sorted(trades, key=lambda trade: trade.gain_pct <= DAY_COST_PCT)[:MAX_DAY_TRADES]


def size_day_trades(trades: Iterable[DayTrade], capital: float, money: float, risk: float,
                    limits: Limits, rules: OrderRules, all_money: float = 0.0,
                    skip: Collection[str] = ()) -> list[DayTrade]:
    """Trades with an amount, as long as the money lasts, and after that with what ``all_money`` would allow.

    The stop costs at most ``risk`` of the capital, and no trade is larger than the limit per stock.
    Nothing is bought of a security in ``skip``, and no trade gets an amount that is expected to bring
    less than it costs.
    """
    def size(trade: DayTrade, available: float) -> float:
        if not trade.base_price or (not trade.short and trade.signal.entity_id in skip):
            return 0.0
        most = min(risk * capital / (max(trade.move_pct, 0.1) / 100), limits.position * capital, available - rules.fee)
        amount = _tradable(most, trade.base_price, rules)
        worthwhile = amount >= rules.smallest and replace(trade, amount=amount).net_pct(rules) > 0
        return amount if worthwhile else 0.0

    sized, left = [], money
    for trade in trades:
        if amount := size(trade, left):
            left -= amount + rules.fee
        sized.append(replace(trade, amount=amount, instead=0.0 if amount else size(trade, all_money)))
    return sized
