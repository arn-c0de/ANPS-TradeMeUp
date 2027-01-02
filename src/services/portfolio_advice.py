"""What the news predictions suggest for the user's own portfolio.

Combines three things: the direction of recent predictions, how much of the
portfolio a security and its sector already make up, and the money available.
The suggestions are rules of thumb on top of uncertain predictions; the GUI shows
the achieved hit rate next to them.
"""
import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from types import SimpleNamespace
from typing import NamedTuple

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.models.database import get_scoped_session, utc_now
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.services.entity_queries import predictable_entity_ids
from src.services.event_calendar import horizon_end
from src.services.horizon_outcomes import HORIZON_SESSIONS
from src.services.market_data import market_data
from src.services.outcome_queries import followed_position, still_running
from src.services.portfolio_paste import plain_name
from src.services.portfolio_valuation import (
    FUND_TYPES,
    CurrencyConverter,
    Holding,
    Portfolio,
    combine_brokers,
    load_portfolio,
    quote_price,
    sector_of,
)
from src.utils.json_helpers import ensure_dict, ensure_list
from src.utils.prediction_math import get_expected_return_pct, get_return_sigma_pct

# A forecast for the next day is no reason to change a portfolio
SIGNAL_HORIZONS = ("5d", "20d")
SIGNAL_MAX_AGE_DAYS = 14
SIGNAL_HALF_LIFE_DAYS = 4

# Probability of rising minus probability of falling
BUY_SCORE = 0.10
REDUCE_SCORE = -0.10
REDUCE_SHARE = 0.25  # part of a position to sell on a negative signal

MIN_IDEA_PREDICTIONS = 2  # one article is not enough for a new position
MAX_IDEAS = 8
MIN_MARKET_CAP = 300e6  # in the base currency; smaller companies move too wildly on thin trading
MIN_ORDER = 50.0  # below this, fees eat the gain
MAX_FEE_SHARE = 0.01  # of an order, for buying and selling it again
DEFAULT_SIGMA_PCT = 8.0  # usual move of a stock over 20 sessions

HIT_RATE_DAYS = 90
ACTIVITY_DAYS = 7
MIN_WEEKLY_SECURITIES = 5  # fewer in a week and the signals can never be evaluated
MIN_SCORED = 100  # fewer predicted price moves that have ended say nothing about the hit rate

# Yahoo's sectors with a fund that covers each
SECTOR_FUNDS = {
    "Technology": "XLK", "Financial Services": "XLF", "Healthcare": "XLV",
    "Consumer Cyclical": "XLY", "Consumer Defensive": "XLP", "Industrials": "XLI",
    "Communication Services": "XLC", "Energy": "XLE", "Utilities": "XLU",
    "Basic Materials": "XLB", "Real Estate": "XLRE",
}


@dataclass(frozen=True)
class Signal:
    """Recent predictions for one entity, newer and more confident ones count more."""
    entity_id: str
    name: str
    score: float  # -1 (falls) to 1 (rises)
    expected_return_pct: float  # average of the 5- and 20-session forecasts
    sigma_pct: float  # over 20 sessions
    predictions: int
    latest_news_id: str | None
    news_ids: tuple[str, ...] = ()  # all articles behind the predictions, newest prediction first


@dataclass(frozen=True)
class Limits:
    """Largest shares of the portfolio, as fractions. Funds are exempt.

    ``risk`` is what a position may lose in a usual month. It keeps securities with
    wild prices smaller than ``position`` alone would.
    """
    position: float = 0.10
    sector: float = 0.30
    risk: float = 0.01


@dataclass(frozen=True)
class OrderRules:
    """What the user's broker allows and charges."""
    fee: float = 0.0  # per order
    whole_shares: bool = False

    @property
    def smallest(self) -> float:
        """Smallest order worth its fees."""
        return max(MIN_ORDER, 2 * self.fee / MAX_FEE_SHARE)


@dataclass(frozen=True)
class Candidate:
    """Something to buy: more of a holding, or a new position."""
    symbol: str
    sector: str
    is_fund: bool
    signal: Signal
    value: float = 0.0  # already held
    price: float | None = None  # of one share, in the base currency


@dataclass(frozen=True)
class Advice:
    """Suggestion for a holding. Action: buy, reduce, overweight, hold, unknown."""
    holding: Holding
    signal: Signal | None
    action: str
    weight: float
    amount: float = 0.0


@dataclass(frozen=True)
class Plan:
    """Everything the suggestions consist of."""
    portfolio: Portfolio
    holdings: list[Holding]  # one per security, linked to its news
    signals: dict[str, Signal]
    ideas: list[Candidate]
    advice: list[Advice]
    orders: dict[str, float]  # amounts for the ideas
    budget: float
    cash: float
    hit_count: int
    hit_rate: float | None
    capital: float  # holdings and money, what the limits are measured against
    limits: Limits
    rules: OrderRules
    paused: bool = False  # no purchases while the emergency mode is on
    always_up: float | None = None  # how often buying all of them would have been right
    bought: frozenset[str] = frozenset()  # bought today, so nothing is added today

    @property
    def failing(self) -> bool:
        return signals_fail(self.hit_count, self.hit_rate, self.always_up)

    @property
    def unproven(self) -> bool:
        return signals_unproven(self.hit_count, self.hit_rate, self.always_up)

    @property
    def doubt(self) -> str:
        """Why unproven predictions are no reason to trade."""
        if self.failing:
            return f"the predictions were recently no better than {self.yardstick}"
        return f"too few predictions have ended to judge them ({self.hit_count} of at least {MIN_SCORED})"

    @property
    def yardstick(self) -> str:
        return yardstick(self.always_up)

    @property
    def spent(self) -> float:
        return sum(self.orders.values()) + sum(a.amount for a in self.advice if a.action == "buy")

    @property
    def fees(self) -> float:
        """Fees of the purchases, which the budget pays as well."""
        return self.rules.fee * (len(self.orders) + sum(a.action == "buy" for a in self.advice))

    def obstacle(self, idea: Candidate) -> str:
        """Why no amount is suggested for an idea."""
        if idea.symbol in self.bought:
            return "you bought it today"
        if self.unproven:
            return self.doubt
        if self.paused:
            return "purchases are paused by the emergency mode"
        if self.budget <= 0:
            return "there is no money to invest"
        if self.budget < self.rules.smallest + self.rules.fee:
            return "your money is less than the smallest sensible order"
        sectors = defaultdict(float, sector_values(self.holdings, estimate=True))
        for other in self.ideas:
            sectors[other.sector] += self.orders.get(other.symbol, 0.0)
        for item in self.advice:
            if item.action == "buy":
                sectors[item.holding.sector] += item.amount
        if not idea.is_fund and self.limits.sector * self.capital - sectors[idea.sector] < self.rules.smallest:
            return f"your limit for the sector {idea.sector} is reached"
        most = room(idea, self.capital, sectors, self.limits)
        if most < self.rules.smallest:
            return "your limits per stock allow less than the smallest sensible order"
        if self.rules.whole_shares and not idea.price:
            return "its price in your currency is unknown"
        if _tradable(min(most, self.budget - self.rules.fee), idea.price, self.rules) < self.rules.smallest:
            return "one share costs more than your money or limits allow"
        return "the money went to stronger signals"


def combine_predictions(rows: Iterable, now) -> dict[str, Signal]:
    """Signals by entity from prediction rows, newest first."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.entity_id].append(row)
    signals = {}
    for entity_id, items in grouped.items():
        total = score = expected = variance = 0.0
        for row in items:
            probabilities = ensure_dict(row.direction_probabilities, {})
            age = (now - row.created_at).total_seconds() / 86400
            confidence = row.confidence if row.calibrated_confidence is None else row.calibrated_confidence
            weight = max(confidence or 0.0, 0.01) * 0.5 ** (age / SIGNAL_HALF_LIFE_DAYS)
            periods = HORIZON_SESSIONS["20d"] / HORIZON_SESSIONS[row.horizon]
            sigma = get_return_sigma_pct(row)
            sigma = DEFAULT_SIGMA_PCT if not sigma else sigma * math.sqrt(periods)
            total += weight
            score += weight * ((probabilities.get("up") or 0.0) - (probabilities.get("down") or 0.0))
            expected += weight * get_expected_return_pct(row)
            variance += weight * sigma ** 2
        news = ensure_list(items[0].related_news_ids, [])
        all_news = dict.fromkeys(str(i) for row in items for i in ensure_list(row.related_news_ids, []))
        signals[entity_id] = Signal(
            entity_id, items[0].entity_name, score / total, expected / total,
            math.sqrt(variance / total), len(items), str(news[0]) if news else None, tuple(all_news),
        )
    return signals


class NewsName(NamedTuple):
    """An entity with recent predictions, as :func:`link_news` needs it."""
    entity_id: str
    name: str


def _gives_signal(horizons: Iterable[str], since: datetime) -> tuple:
    """Conditions for the predictions that signals are made of."""
    return (
        Prediction.created_at >= since,
        Prediction.horizon.in_(tuple(horizons)),
        # Ensembles repeat the predictions they are made of
        Prediction.model_version != ENSEMBLE_MODEL_VERSION,
        Prediction.entity_id.in_(predictable_entity_ids()),
    )


def load_news_names(db: Session) -> dict[str, NewsName]:
    """The entities of :func:`load_signals`, without reading and combining all their predictions."""
    recent = select(Prediction.entity_id).where(
        *_gives_signal(SIGNAL_HORIZONS, utc_now() - timedelta(days=SIGNAL_MAX_AGE_DAYS)))
    return {entity_id: NewsName(entity_id, name) for entity_id, name in db.execute(
        select(Entity.entity_id, Entity.entity_name).where(Entity.entity_id.in_(recent)))}


def load_signals(db: Session, horizons: Iterable[str] = SIGNAL_HORIZONS,
                 since: datetime | None = None) -> dict[str, Signal]:
    """Signals of all entities with recent predictions, by default those that matter for a portfolio."""
    now = utc_now()
    rows = db.execute(
        select(
            Prediction.entity_id, Entity.entity_name, Prediction.horizon, Prediction.created_at,
            Prediction.direction_probabilities, Prediction.expected_return, Prediction.confidence,
            Prediction.calibrated_confidence, Prediction.related_news_ids,
        )
        .join(Entity, Entity.entity_id == Prediction.entity_id)
        .where(*_gives_signal(horizons, since or now - timedelta(days=SIGNAL_MAX_AGE_DAYS)))
        .order_by(Prediction.created_at.desc())
    )
    return combine_predictions(rows, now)


def first_prediction_time() -> datetime | None:
    """When the oldest stored prediction that gives a signal was made."""
    with get_scoped_session() as db:
        return db.scalar(select(func.min(Prediction.created_at)).where(
            Prediction.horizon.in_(SIGNAL_HORIZONS), Prediction.model_version != ENSEMBLE_MODEL_VERSION,
            Prediction.entity_id.in_(predictable_entity_ids())))


def load_past_predictions(since: datetime) -> list[SimpleNamespace]:
    """Predictions since a date, newest first, to rebuild past signals with :func:`combine_predictions`."""
    with get_scoped_session() as db:
        rows = db.execute(
            select(
                Prediction.entity_id, Entity.entity_name, Prediction.horizon, Prediction.created_at,
                Prediction.direction_probabilities, Prediction.expected_return, Prediction.confidence,
            )
            .join(Entity, Entity.entity_id == Prediction.entity_id)
            .where(Prediction.created_at >= since, Prediction.horizon.in_(SIGNAL_HORIZONS),
                   Prediction.model_version != ENSEMBLE_MODEL_VERSION,
                   Prediction.entity_id.in_(predictable_entity_ids()))
            .order_by(Prediction.created_at.desc())
        ).mappings().all()
    # Without the calibrated confidence: it may have been added with later knowledge
    return [SimpleNamespace(**row, calibrated_confidence=None, related_news_ids=None) for row in rows]


# Words that news usually leave out of a company name
_OPTIONAL_WORDS = frozenset({"technologies", "technology", "international"})


@lru_cache(maxsize=4096)
def _news_name(name: str) -> str:
    plain = plain_name(name)
    return " ".join(word for word in plain.split() if word not in _OPTIONAL_WORDS) or plain


def link_news(holdings: list[Holding], signals: Mapping[str, Signal | NewsName]) -> list[Holding]:
    """Holdings with the entity whose news apply, found by company name if necessary.

    News know companies by their US ticker: SAP for SAP.DE. A ticker the user entered
    stays. The symbol without its exchange is no help, as DTE is not Deutsche Telekom.
    """
    by_name: dict[str, list[str]] = defaultdict(list)
    for signal in signals.values():
        by_name[_news_name(signal.name)].append(signal.entity_id)
    linked = []
    for holding in holdings:
        matches = by_name.get(_news_name(holding.name), [])
        if (holding.prediction_ticker == holding.symbol and holding.symbol not in signals
                and not holding.is_fund and len(matches) == 1):
            holding = replace(holding, prediction_ticker=matches[0])
        linked.append(holding)
    return linked


def load_headlines(db: Session, signals: Iterable[Signal]) -> dict[str, tuple[str, str]]:
    """Title and URL of the latest article behind each signal, by entity."""
    wanted = {s.entity_id: s.latest_news_id for s in signals if s.latest_news_id}
    if not wanted:
        return {}
    articles = {
        str(news_id): (title, url)
        for news_id, title, url in db.execute(
            select(RawNews.news_id, RawNews.title, RawNews.url)
            .where(RawNews.news_id.in_(set(wanted.values()))))
    }
    return {entity: articles[news] for entity, news in wanted.items() if news in articles}


def load_evidence(db: Session, signals: Iterable[Signal]) -> dict[str, list[dict]]:
    """Articles behind each signal by entity, newest first. ``sentiment`` is the one towards the entity."""
    wanted = {s.entity_id: s.news_ids for s in signals if s.news_ids}
    ids = {news_id for news_ids in wanted.values() for news_id in news_ids}
    if not ids:
        return {}
    articles = {str(row.news_id): dict(row._mapping) for row in db.execute(
        select(RawNews.news_id, RawNews.title, RawNews.url, RawNews.source, RawNews.published_at,
               sentiment_overall_sql().label("sentiment"))
        .outerjoin(ProcessedNews, ProcessedNews.news_id == RawNews.news_id).where(RawNews.news_id.in_(ids)))}
    moods = {(entity, str(news_id)): mood for entity, news_id, mood in db.execute(
        select(NewsEntityMapping.entity_id, NewsEntityMapping.news_id, func.avg(NewsEntityMapping.sentiment))
        .where(NewsEntityMapping.news_id.in_(ids), NewsEntityMapping.entity_id.in_(wanted),
               NewsEntityMapping.sentiment.is_not(None))
        .group_by(NewsEntityMapping.entity_id, NewsEntityMapping.news_id))}
    return {entity: sorted(
        ({**articles[i], "sentiment": moods.get((entity, i), articles[i]["sentiment"])}
         for i in news_ids if i in articles),
        key=lambda article: article["published_at"], reverse=True) for entity, news_ids in wanted.items()}


class HitRate(NamedTuple):
    """Recently ended predictions of a rise or fall, the share that was right, and that of rising prices."""
    count: int
    rate: float | None
    always_up: float | None = None


def _predicted_move() -> tuple:
    """What makes predictions one piece of evidence: the same security, horizon, day and direction.

    Thirty articles about one report make thirty predictions, but the price moves once.
    Counted one by one, a single busy day looked like the 100 results it takes to judge.
    """
    return (Prediction.entity_id, Prediction.horizon,
            func.date(func.timezone("UTC", Prediction.created_at)), followed_position())


def load_hit_rate(db: Session, horizons: Iterable[str] = SIGNAL_HORIZONS) -> HitRate:
    """How often recent predictions of a rise or fall were right, and buying all of them would have been.

    Counts price moves, not predictions, see :func:`_predicted_move`. "Flat" is right in
    about a third of the cases by chance, and gives no signal. Counted as well, it pulled
    good signals below the 50% of a coin toss.
    """
    moves = (
        select(func.avg(cast(PredictionOutcome.horizon_correct, Integer)).label("hit"),
               func.avg(cast(PredictionOutcome.horizon_return > 0, Integer)).label("rose"))
        .join(Prediction, Prediction.prediction_id == PredictionOutcome.prediction_id)
        .where(
            PredictionOutcome.horizon_correct.is_not(None),
            PredictionOutcome.horizon_resolved_at >= utc_now() - timedelta(days=HIT_RATE_DAYS),
            Prediction.horizon.in_(tuple(horizons)),
            Prediction.model_version != ENSEMBLE_MODEL_VERSION,
            followed_position().is_not(None),
        )
        .group_by(*_predicted_move())
    ).subquery()
    count, rate, always_up = db.execute(
        select(func.count(), func.avg(moves.c.hit), func.avg(moves.c.rose))).one()
    return HitRate(count, *(None if share is None else float(share) for share in (rate, always_up)))


def judged_from(db: Session, count: int, horizons: Iterable[str] = SIGNAL_HORIZONS) -> date | None:
    """Day on which enough of the predictions made so far have ended to judge them; None if more are needed.

    ``count``: how many price moves have ended, as :func:`load_hit_rate` counts them. It can
    take longer, as some never get a price.
    """
    running = db.execute(select(Prediction.horizon, func.min(Prediction.created_at)).where(
        still_running(), Prediction.horizon.in_(tuple(horizons)),
        Prediction.model_version != ENSEMBLE_MODEL_VERSION, followed_position().is_not(None),
    ).group_by(*_predicted_move())).all()
    ends = Counter(horizon_end(made, horizon).date() for horizon, made in running)
    for day in sorted(ends):
        count += ends[day]
        if count >= MIN_SCORED:
            return day
    return None


def waiting_time(day: date | None) -> str:
    """When the predictions can be judged, in words."""
    if day is None:
        return "The predictions that are still running are not enough for that, so new ones are needed."
    return f"With the predictions made so far, that is on {day:%a, %d %b %Y} at the earliest."


def load_activity(db: Session) -> tuple[int, datetime | None]:
    """Securities with new predictions in the last days, and the time of the latest prediction."""
    usable = (Prediction.horizon.in_(SIGNAL_HORIZONS), Prediction.model_version != ENSEMBLE_MODEL_VERSION,
              Prediction.entity_id.in_(predictable_entity_ids()))
    since = utc_now() - timedelta(days=ACTIVITY_DAYS)
    return db.execute(select(
        select(func.count(Prediction.entity_id.distinct())).where(*usable, Prediction.created_at >= since)
        .scalar_subquery(),
        select(func.max(Prediction.created_at)).where(*usable).scalar_subquery(),
    )).one()


def signals_fail(count: int, rate: float | None, always_up: float | None = None) -> bool:
    """Whether enough predictions have ended to see that they are of no use.

    They have to beat a coin toss, and buying the same securities without any news:
    while most prices rise, calls of a rise are right more often than not by themselves.
    """
    return count >= MIN_SCORED and rate is not None and rate <= max(0.5, always_up or 0.0)


def signals_unproven(count: int, rate: float | None, always_up: float | None = None) -> bool:
    """Whether the predictions give no reason to trade: too few have ended, or they are of no use."""
    return count < MIN_SCORED or rate is None or signals_fail(count, rate, always_up)


def may_be_luck(count: int, rate: float, always_up: float | None = None) -> bool:
    """Whether the lead is less than two standard errors. Calls of one day move together, so it is a lower limit."""
    return rate - max(0.5, always_up or 0.0) < 2 * (0.25 / count) ** 0.5


def yardstick(always_up: float | None) -> str:
    """What the hit rate has to beat, in words."""
    return f"buying all of them ({always_up:.0%})" if (always_up or 0.0) > 0.5 else "a coin toss"


def sector_values(holdings: Iterable[Holding], estimate: bool = False) -> dict[str, float]:
    """Value per sector, largest first; holdings without a price are left out or estimated by their cost."""
    values: dict[str, float] = defaultdict(float)
    for holding in holdings:
        if value := holding.worth if estimate else holding.value:
            values[holding.sector] += value
    return dict(sorted(values.items(), key=lambda item: -item[1]))


def effective_positions(holdings: Iterable[Holding]) -> float:
    """How many equally large positions would be as spread out as these."""
    values = [holding.value for holding in holdings if holding.value]
    return sum(values) ** 2 / sum(value ** 2 for value in values) if values else 0.0


def room(candidate: Candidate, total: float, sectors: dict[str, float], limits: Limits) -> float:
    """Most that can be added to a position within all limits."""
    if candidate.is_fund:
        return math.inf
    largest = min(limits.position, limits.risk / (max(candidate.signal.sigma_pct, 1.0) / 100)) * total
    return min(largest - candidate.value, limits.sector * total - sectors.get(candidate.sector, 0.0))


def allocate(
    budget: float, candidates: Iterable[Candidate], total: float,
    sectors: dict[str, float], limits: Limits, rules: OrderRules = OrderRules(),
) -> dict[str, float]:
    """Split ``budget`` over the candidates without exceeding the limits.

    Strong signals, calm prices and sectors with little weight get more. ``total``
    is the portfolio including the budget. Money that fits nowhere is left over.
    The budget pays the fees as well; the amounts are without them.
    """
    smallest, fee = rules.smallest, rules.fee
    if budget < smallest + fee or total <= 0:
        return {}
    sectors = dict(sectors)

    def priority(candidate: Candidate) -> float:
        filled = 0.0 if candidate.is_fund else sectors.get(candidate.sector, 0.0) / (limits.sector * total)
        return candidate.signal.score / max(candidate.signal.sigma_pct, 1.0) * (1 - 0.5 * min(filled, 1.0))

    def possible(candidate: Candidate) -> bool:
        most = min(room(candidate, total, sectors, limits), budget - fee)
        return most >= smallest and _tradable(most, candidate.price, rules) >= smallest

    ranked = sorted(
        ((priority(c), c) for c in candidates if possible(c)), key=lambda item: -item[0],
    )[:int(budget // (smallest + fee))]
    orders, left = {}, budget
    remaining = sum(weight for weight, _ in ranked)
    for weight, candidate in ranked:
        # Whatever a limit keeps from one candidate goes to those after it
        amount = min(max(left * weight / remaining - fee, smallest), left - fee,
                     room(candidate, total, sectors, limits))
        amount = _tradable(amount, candidate.price, rules)
        if amount < smallest and rules.whole_shares:
            # Its part of the money buys no whole share, but the money may
            amount = _tradable(math.ceil(smallest / candidate.price - 1e-9) * candidate.price, candidate.price, rules)
            if amount > min(left - fee, room(candidate, total, sectors, limits)) + 1e-9:
                amount = 0.0
        remaining -= weight
        if amount < smallest:
            continue
        orders[candidate.symbol] = amount
        sectors[candidate.sector] = sectors.get(candidate.sector, 0.0) + amount
        left -= amount + fee
    return orders


def _tradable(amount: float, price: float | None, rules: OrderRules) -> float:
    """The part of an amount that buys whole shares, if only those can be bought."""
    if not rules.whole_shares:
        return amount
    return math.floor(amount / price + 1e-9) * price if price else 0.0


def _sellable(amount: float, holding: Holding, rules: OrderRules) -> float:
    """Amount of a sale: worth its fee, or all there is, and in whole shares if only those can be sold."""
    smallest = min(rules.smallest, holding.value)
    amount = max(amount, smallest)
    if not rules.whole_shares:
        return amount
    price = holding.value / holding.quantity
    shares = max(round(amount / price), math.ceil(smallest / price - 1e-9))
    return min(shares, holding.quantity) * price


def advise(
    holdings: list[Holding], signals: dict[str, Signal], ideas: list[Candidate],
    budget: float, limits: Limits, rules: OrderRules = OrderRules(), capital: float | None = None,
    trust_signals: bool = True, skip: Collection[str] = (),
) -> tuple[list[Advice], dict[str, float]]:
    """Advice per holding (one per security), and the amounts for the new ideas.

    The limits are shares of ``capital``, by default the holdings and the budget.
    Without ``trust_signals``, bad news are no reason to sell. Nothing is bought of the symbols in ``skip``.
    """
    value = sum(holding.value or 0.0 for holding in holdings)
    total = sum(holding.worth for holding in holdings) + budget if capital is None else capital
    sectors = sector_values(holdings, estimate=True)
    buys = [
        Candidate(h.symbol, h.sector, h.is_fund, signals[h.prediction_ticker], h.value,
                  h.value / h.quantity)
        for h in holdings
        if h.value and h.symbol not in skip and h.prediction_ticker in signals and signals[h.prediction_ticker].score >= BUY_SCORE
    ]
    new = [idea for idea in ideas if idea.symbol not in skip]  # bought and sold again today
    orders = allocate(budget, [*buys, *new], total, sectors, limits, rules)

    advice = []
    for holding in holdings:
        signal = signals.get(holding.prediction_ticker)
        if not holding.value:
            advice.append(Advice(holding, signal, "unknown", 0.0))
            continue
        weight = holding.value / value
        # Measured like the room for purchases, which counts the money as well
        excess = 0.0 if holding.is_fund else max(holding.value - limits.position * total, 0.0)
        # A rest worth less than the fee would cost money to sell
        if trust_signals and signal and signal.score <= REDUCE_SCORE and holding.value > rules.fee:
            amount = _sellable(max(excess, REDUCE_SHARE * holding.value), holding, rules)
            item = Advice(holding, signal, "reduce", weight, amount)
        elif excess >= rules.smallest:  # nobody pays a fee to trim a few euros
            item = Advice(holding, signal, "overweight", weight, _sellable(excess, holding, rules))
        elif holding.symbol in orders:
            item = Advice(holding, signal, "buy", weight, orders[holding.symbol])
        else:
            item = Advice(holding, signal, "hold", weight)
        advice.append(item)
    return advice, {idea.symbol: orders[idea.symbol] for idea in ideas if idea.symbol in orders}


def idea_signals(signals: dict[str, Signal], holdings: Iterable[Holding]) -> list[Signal]:
    """The strongest positive signals for securities not held, best first."""
    held = {ticker for h in holdings for ticker in (h.symbol, h.prediction_ticker)}
    return sorted(
        (s for s in signals.values()
         if s.entity_id not in held and s.score >= BUY_SCORE and s.predictions >= MIN_IDEA_PREDICTIONS),
        key=lambda s: -s.score / max(s.sigma_pct, 1.0),
    )


def find_ideas(
    signals: dict[str, Signal], holdings: Iterable[Holding], fx: CurrencyConverter,
) -> list[Candidate]:
    """New positions worth considering; looks up sector, size and price of each."""
    ranked = idea_signals(signals, holdings)[:3 * MAX_IDEAS]
    quotes = market_data.get_multiple_quotes([signal.entity_id for signal in ranked])
    ideas = []
    for signal in ranked:
        quote = quotes.get(signal.entity_id)
        priced = quote_price(quote)
        if priced is None:
            continue
        # Yahoo states the size in the currency of the listing
        if 0 < (quote.get("market_cap") or 0) * (fx.rate(priced[1]) or 1.0) < MIN_MARKET_CAP:
            continue
        kind = quote.get("asset_type")
        ideas.append((Candidate(signal.entity_id, sector_of(kind, quote.get("sector")),
                                kind in FUND_TYPES, signal), *priced))
    return [replace(idea, price=price * rate if (rate := fx.rate(currency)) else None)
            for idea, price, currency in ideas[:MAX_IDEAS]]


def unbooked_money(portfolio: Portfolio, brokers: Collection[str] | None = None) -> float:
    """What sales brought in less what purchases cost since the cash balances were entered, in the base currency.

    Trades do not change the balances. Only trades entered after the balance of their broker and made
    since that day count; a broker without a balance has nothing to change.
    """
    entered: dict[str, datetime] = {}
    for entry in portfolio.cash:
        if brokers and entry.broker not in brokers:
            continue
        entered[entry.broker] = max(entry.updated_at, entered.get(entry.broker, entry.updated_at))
    total = 0.0
    for trade in portfolio.transactions:
        since = entered.get(trade.broker)
        if trade.kind not in ("buy", "sell") or since is None or trade.created_at <= since \
                or trade.traded_on < since.astimezone().date():  # the day of the user, not in UTC
            continue
        value, fee = float(trade.quantity * trade.price), float(trade.fee or 0)
        total += (value - fee if trade.kind == "sell" else -value - fee) * (portfolio.fx.rate(trade.currency) or 0.0)
    return total


def available_cash(portfolio: Portfolio) -> float:
    """The cash balances less what trades recorded since have cost."""
    return max(portfolio.cash_value() + unbooked_money(portfolio), 0.0)


def make_plan(base: str, budget: float | None, limits: Limits, rules: OrderRules,
              paused: bool = False, today: date | None = None, reserve: float | None = None) -> Plan:
    """Suggestions for the stored portfolio. Without a budget, the cash is invested.

    The cash is what is left of it after the trades recorded since it was entered. With ``today``, nothing
    is bought again that was bought on that day: the next suggestion would follow every purchase.
    ``reserve`` is cash the user needs soon; it is not invested, but still counts as owned.
    """
    portfolio = load_portfolio(base)
    cash = available_cash(portfolio)
    bought = {t.symbol for t in portfolio.transactions if t.kind == "buy" and t.traded_on == today} if today else set()
    budget = max(cash - max(reserve or 0.0, 0.0) if budget is None else budget, 0.0)
    with get_scoped_session() as db:
        signals = load_signals(db)
        hits = HitRate(*load_hit_rate(db))
    holdings = link_news(combine_brokers(portfolio.holdings), signals)
    ideas = find_ideas(signals, holdings, portfolio.fx)
    # Cash that is not to be invested is still part of what the user owns
    capital = sum(holding.worth for holding in holdings) + max(budget, cash)
    unproven = signals_unproven(*hits)
    if paused or unproven:
        budget = 0.0
    advice, orders = advise(holdings, signals, ideas, budget, limits, rules, capital, not unproven, bought)
    return Plan(portfolio, holdings, signals, ideas, advice, orders, budget, cash, hits.count, hits.rate,
                capital, limits, rules, paused, hits.always_up, frozenset(bought))
