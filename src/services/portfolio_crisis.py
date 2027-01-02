"""Emergency mode of the portfolio: what to sell in a crisis, and what not.

It never suggests to sell everything. After past shocks prices were higher a
month later more often than not (scripts/evaluate_crisis_rule.py), so each sale
needs a reason of its own: money needed soon, a position above the limit, or bad
news about the company itself.
"""
import math
from collections.abc import Iterable
from dataclasses import dataclass

from src.services.market_crisis import EMERGENCY, Situation
from src.services.portfolio_advice import REDUCE_SCORE, Limits, OrderRules, Plan, Signal
from src.services.portfolio_valuation import Holding

MODES = {"auto": "Automatic", "on": "On", "off": "Off"}

CRISIS_REDUCE_SHARE = 0.5  # of a holding with bad news of its own; 25% on usual days
SEVERE_FALL = 0.34  # S&P 500 from February to March 2020

# Result of scripts/evaluate_crisis_rule.py, 1990 to 2026
PAST_SHOCKS = 38
PAST_HIGHER = 0.74  # share of them with higher prices 20 sessions later
PAST_AVERAGE = 2.3  # percent
PAST_BAD = -5.6  # percent; one in ten was worse


@dataclass(frozen=True)
class CrisisSale:
    holding: Holding
    amount: float
    reasons: tuple[str, ...]
    details: tuple[str, ...] = ()  # the figures behind the reasons
    signal: Signal | None = None  # if bad news are one of them


@dataclass(frozen=True)
class CrisisPlan:
    sales: list[CrisisSale]
    value: float  # of all holdings with a price
    cash: float
    needed: float
    missing: float  # of the money needed, even after all sales and their fees

    @property
    def severe_loss(self) -> float:
        """Loss if the holdings fell like the market in 2020."""
        return self.value * SEVERE_FALL


def is_active(mode: str | None, situation: Situation | None) -> bool:
    """Whether the emergency mode applies. Automatic follows the situation."""
    if mode in ("on", "off"):
        return mode == "on"
    return situation is not None and situation.level == EMERGENCY


def plan_sales(
    holdings: Iterable[Holding], signals: dict[str, Signal], limits: Limits, rules: OrderRules,
    cash: float = 0.0, needed: float = 0.0, trust_signals: bool = True,
) -> CrisisPlan:
    """Sales for a crisis, largest first. ``needed`` is money the user must have soon."""
    holdings = list(holdings)
    priced = [h for h in holdings if h.value and h.quantity]
    value = sum(h.value for h in priced)
    capital = sum(h.worth for h in holdings) + cash  # what the limit is measured against
    amounts: dict[str, float] = {}
    reasons: dict[str, list[str]] = {h.symbol: [] for h in priced}
    details: dict[str, list[str]] = {h.symbol: [] for h in priced}
    bad_signals: dict[str, Signal] = {}

    def tradable(amount: float, holding: Holding) -> float:
        """Rounded up to whole shares if necessary: a sale must bring in enough."""
        if rules.whole_shares:
            price = holding.value / holding.quantity
            amount = math.ceil(amount / price - 1e-9) * price
        return min(amount, holding.value)

    for holding in priced:
        signal = signals.get(holding.prediction_ticker)
        excess = 0.0 if holding.is_fund else holding.value - limits.position * capital
        bad_news = CRISIS_REDUCE_SHARE * holding.value \
            if trust_signals and signal and signal.score <= REDUCE_SCORE else 0.0
        amount = tradable(max(excess, bad_news, 0.0), holding)
        # A rest worth less than the fee would cost money to sell
        if amount < min(rules.smallest, holding.value) or amount <= rules.fee:
            continue
        amounts[holding.symbol] = amount
        if excess > 0:
            reasons[holding.symbol].append(f"above your {limits.position:.0%} limit")
            details[holding.symbol].append(
                f"It makes up {holding.value / capital:.1%} of your holdings and cash. "
                f"Your limit for one stock is {limits.position:.0%}; what is above it is sold.")
        if bad_news:
            reasons[holding.symbol].append("bad news about it")
            bad_signals[holding.symbol] = signal
            details[holding.symbol].append(
                f"In a crisis, {CRISIS_REDUCE_SHARE:.0%} of a holding is sold when its news signal is at "
                f"{REDUCE_SCORE:+.2f} or below.")
        if excess > 0 and bad_news:
            details[holding.symbol].append("The larger of the two amounts counts.")

    # Each sale brings in its amount less the fee
    missing = needed - cash - sum(amount - rules.fee for amount in amounts.values())
    # Single stocks first, as a fund is spread out already; the largest need the fewest orders
    for holding in sorted(priced, key=lambda h: (h.is_fund, -h.value)):
        if missing <= 0.005:
            break
        before = amounts.get(holding.symbol, 0.0)
        fee = 0.0 if before else rules.fee
        # An order that exists already is worth its fee, however little is added to it
        wanted = before + missing if before else max(missing + fee, rules.smallest)
        amount = tradable(min(wanted, holding.value), holding)
        if amount - before > fee:
            amounts[holding.symbol] = amount
            reasons[holding.symbol].append("money you need soon")
            details[holding.symbol].append(
                "Your cash and the other sales do not cover the money you need. Single stocks are sold before "
                "funds, which are spread out already, and the largest first, as that takes the fewest orders.")
            missing -= amount - before - fee

    sales = [CrisisSale(h, amounts[h.symbol], tuple(reasons[h.symbol]), tuple(details[h.symbol]),
                        bad_signals.get(h.symbol)) for h in priced if h.symbol in amounts]
    return CrisisPlan(sorted(sales, key=lambda sale: -sale.amount), value, cash, needed,
                      missing if missing > 0.005 else 0.0)


def crisis_plan(plan: Plan, needed: float | None) -> CrisisPlan:
    """Sales for the stored portfolio. Signals that have not proven themselves give no reason to sell."""
    return plan_sales(plan.holdings, plan.signals, plan.limits, plan.rules, plan.cash,
                      max(needed or 0.0, 0.0), not plan.unproven)
