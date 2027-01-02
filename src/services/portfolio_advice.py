"""What the news predictions suggest for the user's own portfolio.

Combines three things: the direction of recent predictions, how much of the
portfolio a security and its sector already make up, and the money available.
The suggestions are rules of thumb on top of uncertain predictions; the GUI shows
the achieved hit rate next to them.
"""
import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.models.database import utc_now
from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.models.raw_news import RawNews
from src.services.entity_queries import predictable_entity_ids
from src.services.horizon_outcomes import HORIZON_SESSIONS
from src.services.market_data import market_data
from src.services.portfolio_valuation import FUND_TYPES, Holding, quote_price, sector_of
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
MIN_MARKET_CAP = 300e6  # smaller companies move too wildly on thin trading
MIN_ORDER = 50.0  # below this, fees eat the gain
DEFAULT_SIGMA_PCT = 8.0  # usual move of a stock over 20 sessions

HIT_RATE_DAYS = 90
MIN_SCORED = 100  # fewer ended predictions say nothing about the hit rate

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


@dataclass(frozen=True)
class Limits:
    """Largest shares of the portfolio, as fractions. Funds are exempt."""
    position: float = 0.10
    sector: float = 0.30


@dataclass(frozen=True)
class Candidate:
    """Something to buy: more of a holding, or a new position."""
    symbol: str
    sector: str
    is_fund: bool
    signal: Signal
    value: float = 0.0  # already held


@dataclass(frozen=True)
class Advice:
    """Suggestion for a holding. Action: buy, reduce, overweight, hold, unknown."""
    holding: Holding
    signal: Signal | None
    action: str
    weight: float
    amount: float = 0.0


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
        signals[entity_id] = Signal(
            entity_id, items[0].entity_name, score / total, expected / total,
            math.sqrt(variance / total), len(items), str(news[0]) if news else None,
        )
    return signals


def load_signals(db: Session) -> dict[str, Signal]:
    """Signals of all entities with recent predictions."""
    now = utc_now()
    rows = db.execute(
        select(
            Prediction.entity_id, Entity.entity_name, Prediction.horizon, Prediction.created_at,
            Prediction.direction_probabilities, Prediction.expected_return, Prediction.confidence,
            Prediction.calibrated_confidence, Prediction.related_news_ids,
        )
        .join(Entity, Entity.entity_id == Prediction.entity_id)
        .where(
            Prediction.created_at >= now - timedelta(days=SIGNAL_MAX_AGE_DAYS),
            Prediction.horizon.in_(SIGNAL_HORIZONS),
            # Ensembles repeat the predictions they are made of
            Prediction.model_version != ENSEMBLE_MODEL_VERSION,
            Prediction.entity_id.in_(predictable_entity_ids()),
        )
        .order_by(Prediction.created_at.desc())
    )
    return combine_predictions(rows, now)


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


def load_hit_rate(db: Session) -> tuple[int, float | None]:
    """Number of recently ended predictions, and the share with the right direction."""
    count, rate = db.execute(
        select(func.count(), func.avg(cast(PredictionOutcome.horizon_correct, Integer)))
        .join(Prediction, Prediction.prediction_id == PredictionOutcome.prediction_id)
        .where(
            PredictionOutcome.horizon_correct.is_not(None),
            PredictionOutcome.horizon_resolved_at >= utc_now() - timedelta(days=HIT_RATE_DAYS),
            Prediction.horizon.in_(SIGNAL_HORIZONS),
            Prediction.model_version != ENSEMBLE_MODEL_VERSION,
        )
    ).one()
    return count, None if rate is None else float(rate)


def signals_fail(count: int, rate: float | None) -> bool:
    """Whether enough predictions have ended to see that they are no better than chance."""
    return count >= MIN_SCORED and rate is not None and rate <= 0.5


def sector_values(holdings: Iterable[Holding]) -> dict[str, float]:
    """Value per sector, largest first; holdings without a price are left out."""
    values: dict[str, float] = defaultdict(float)
    for holding in holdings:
        if holding.value:
            values[holding.sector] += holding.value
    return dict(sorted(values.items(), key=lambda item: -item[1]))


def effective_positions(holdings: Iterable[Holding]) -> float:
    """How many equally large positions would be as spread out as these."""
    values = [holding.value for holding in holdings if holding.value]
    return sum(values) ** 2 / sum(value ** 2 for value in values) if values else 0.0


def allocate(
    budget: float, candidates: Iterable[Candidate], total: float,
    sectors: dict[str, float], limits: Limits,
) -> dict[str, float]:
    """Split ``budget`` over the candidates without exceeding the limits.

    Strong signals, calm prices and sectors with little weight get more. ``total``
    is the portfolio including the budget. Money that fits nowhere is left over.
    """
    if budget < MIN_ORDER or total <= 0:
        return {}
    sectors = dict(sectors)

    def room(candidate: Candidate) -> float:
        if candidate.is_fund:
            return math.inf
        return min(limits.position * total - candidate.value,
                   limits.sector * total - sectors.get(candidate.sector, 0.0))

    def priority(candidate: Candidate) -> float:
        filled = 0.0 if candidate.is_fund else sectors.get(candidate.sector, 0.0) / (limits.sector * total)
        return candidate.signal.score / max(candidate.signal.sigma_pct, 1.0) * (1 - 0.5 * min(filled, 1.0))

    ranked = sorted(
        ((priority(c), c) for c in candidates if room(c) >= MIN_ORDER), key=lambda item: -item[0],
    )[:int(budget // MIN_ORDER)]
    orders, left = {}, budget
    remaining = sum(weight for weight, _ in ranked)
    for weight, candidate in ranked:
        # Whatever a limit keeps from one candidate goes to those after it
        amount = min(max(left * weight / remaining, MIN_ORDER), left, room(candidate))
        remaining -= weight
        if amount < MIN_ORDER:
            continue
        orders[candidate.symbol] = amount
        sectors[candidate.sector] = sectors.get(candidate.sector, 0.0) + amount
        left -= amount
    return orders


def advise(
    holdings: list[Holding], signals: dict[str, Signal], ideas: list[Candidate],
    budget: float, limits: Limits,
) -> tuple[list[Advice], dict[str, float]]:
    """Advice per holding (one per security), and the amounts for the new ideas."""
    value = sum(holding.value or 0.0 for holding in holdings)
    total = value + budget
    sectors = sector_values(holdings)
    buys = [
        Candidate(h.symbol, h.sector, h.is_fund, signals[h.prediction_ticker], h.value)
        for h in holdings
        if h.value and h.prediction_ticker in signals and signals[h.prediction_ticker].score >= BUY_SCORE
    ]
    orders = allocate(budget, [*buys, *ideas], total, sectors, limits)

    advice = []
    for holding in holdings:
        signal = signals.get(holding.prediction_ticker)
        if not holding.value:
            advice.append(Advice(holding, signal, "unknown", 0.0))
            continue
        weight = holding.value / value
        # Measured like the room for purchases, which counts the money to invest
        excess = 0.0 if holding.is_fund else max(holding.value - limits.position * total, 0.0)
        if signal and signal.score <= REDUCE_SCORE:
            item = Advice(holding, signal, "reduce", weight, max(excess, REDUCE_SHARE * holding.value))
        elif excess:
            item = Advice(holding, signal, "overweight", weight, excess)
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


def find_ideas(signals: dict[str, Signal], holdings: Iterable[Holding]) -> list[Candidate]:
    """New positions worth considering; looks up sector and size of each."""
    ranked = idea_signals(signals, holdings)[:3 * MAX_IDEAS]
    quotes = market_data.get_multiple_quotes([signal.entity_id for signal in ranked])
    ideas = []
    for signal in ranked:
        quote = quotes.get(signal.entity_id)
        if quote_price(quote) is None or 0 < (quote.get("market_cap") or 0) < MIN_MARKET_CAP:
            continue
        kind = quote.get("asset_type")
        ideas.append(Candidate(signal.entity_id, sector_of(kind, quote.get("sector")),
                               kind in FUND_TYPES, signal))
    return ideas[:MAX_IDEAS]
