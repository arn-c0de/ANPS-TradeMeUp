"""Replay of stored articles against the prices that followed.

Scores and predicts with the code of the live agents, as of the time an article
was published, and compares the result with the realised return. Nothing is
written: the parameters under test only exist in memory.

Reads the separate backtest database, see ``scripts/backtest.py`` and
``docs/technical/BACKTESTING.md``.
"""
import itertools
import math
import random
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from statistics import mean
from types import SimpleNamespace

import pandas as pd
from scipy.stats import t as student_t
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.agents.impact_scoring_agent import ImpactScoringAgent
from src.agents.prediction_agent import PredictionAgent
from src.agents.regime_detection_agent import RegimeDetectionAgent
from src.config.settings import settings
from src.ml.feature_engineering import FeatureEngineer
from src.models.analysis import ImpactScore, SurpriseScore
from src.models.data_quality import DataQualityScore
from src.models.entities import Entity, NewsEntityMapping
from src.models.predictions import MarketData
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.entity_queries import predictable_entity_ids
from src.services.horizon_outcomes import (
    BAR_LENGTH,
    HORIZON_SESSIONS,
    SESSION_CLOSE,
    completed_bars,
    forward_return,
    naive_utc,
    normalize_daily_bars,
)
from src.utils.news_timing import (
    DATE,
    GOOGLE_NEWS_TIME,
    OBSERVED,
    PUBLICATION_PRECISION,
    TIMESTAMP,
    UNKNOWN,
    UPDATED,
    google_date_only,
)
from src.utils.prediction_math import Z_P95, direction_from_probabilities

BENCHMARK = "SPY"

# Raise it with every change that alters the result of a test, also in the agents that are
# replayed. The dashboard then marks the results of earlier versions and can repeat them.
# 2: market return over the days of the position, articles in the order they became known
# 3: publication-time provenance and replay from observation when publication is uncertain
# 6: ranges of a tuning widen with the number of combinations; doubled costs, gains and losses
CALCULATION_VERSION = 6

VOLATILITY_INDEX = "^VIX"

# Time from publication to the prediction: feeds and the pipeline take a while
DEFAULT_DELAY_MINUTES = 30
# Commission and spread of a round trip in basis points
DEFAULT_COST_BPS = 10.0
DEFAULT_HOLDOUT_DAYS = 30

MIN_TRADES = 100  # below these a result is noise, whatever it looks like
MIN_DAYS = 20
MIN_PERIODS = 4  # times the horizon: trades of neighbouring days share most of their sessions
BOOTSTRAP_ROUNDS = 1000
MAX_GRID = 500

_EVENTS = tuple(ImpactScoringAgent.EVENT_SEVERITY)

# Tunable name -> (agent, attribute, key of a dictionary attribute, lowest, highest).
# The attribute is where a value that proved itself has to be entered.
PARAMETERS: dict[str, tuple[str, str, str | None, float, float]] = {
    "threshold": ("settings", "min_prediction_impact_threshold", None, 0.0, 1.0),
    "min_confidence": ("filter", "min_confidence", None, 0.0, 1.0),
    "sentiment_tilt": ("prediction", "SENTIMENT_TILT_WEIGHT", None, -1.0, 1.0),
    "surprise_tilt": ("prediction", "SURPRISE_TILT_WEIGHT", None, -1.0, 1.0),
    "move_per_impact": ("prediction", "HEURISTIC_MOVE_PER_IMPACT", None, 0.0, 0.5),
    **{f"weight.{key}": ("impact", "WEIGHTS", key, 0.0, 1.0) for key in ImpactScoringAgent.WEIGHTS},
    **{f"exposure.{key}": ("impact", "EXPOSURE_WEIGHTS", key, 0.0, 1.0)
       for key in ImpactScoringAgent.EXPOSURE_WEIGHTS},
    **{f"severity.{key}": ("impact", "EVENT_SEVERITY", key, 0.0, 1.0) for key in _EVENTS},
}


def default_parameters() -> dict[str, float]:
    """The values the live pipeline uses."""
    owners = {"settings": settings, "impact": ImpactScoringAgent, "prediction": PredictionAgent}
    values = {}
    for name, (owner, attribute, key, _, _) in PARAMETERS.items():
        if owner == "filter":
            values[name] = 0.0
            continue
        value = getattr(owners[owner], attribute)
        values[name] = float(value if key is None else value[key])
    return values


def parse_parameter(text: str) -> tuple[str, list[float]]:
    """Read ``name=1`` or ``name=1,2,3``; raises ValueError with a usable message."""
    name, separator, values = text.partition("=")
    name = name.strip()
    if name not in PARAMETERS:
        raise ValueError(f"unknown parameter {name!r}, see the params command")
    if not separator:
        raise ValueError(f"expected {name}=VALUE")
    low, high = PARAMETERS[name][3:]
    try:
        numbers = [float(value) for value in values.split(",")]
    except ValueError:
        raise ValueError(f"{name}: {values!r} is not a number") from None
    for number in numbers:
        if not low <= number <= high:  # also refuses NaN
            raise ValueError(f"{name}: {number} is not between {low} and {high}")
    return name, numbers


def expand_grid(grid: dict[str, list[float]]) -> list[dict[str, float]]:
    """All combinations of the given values."""
    size = math.prod(len(values) for values in grid.values())
    if size > MAX_GRID:
        raise ValueError(f"{size} combinations are more than {MAX_GRID}; each one raises the "
                         "chance that the best is best by luck")
    return [dict(zip(grid, values, strict=True)) for values in itertools.product(*grid.values())]


class _ReplayImpactAgent(ImpactScoringAgent):
    """The live scoring, with the age of the article at the time of the replay."""

    def __init__(self, age_hours: float, entity_ids: Iterable[str]):
        super().__init__()
        self._age_hours = age_hours
        # Asks no provider for sectors; the import stored the known ones
        self._sector_looked_up.update(entity_ids)

    def _news_age_hours(self, published_at):
        return self._age_hours


class _Rows:
    """Stands in for a session where the scoring only calls ``get``."""

    def __init__(self, *rows):
        self._rows = {type(row): row for row in rows if row is not None}

    def get(self, model, _key):
        return self._rows.get(model)


@dataclass(frozen=True)
class Sample:
    """One article and entity, with all that does not depend on the parameters."""
    rows: _Rows
    mapping: NewsEntityMapping
    surprise_factor: float
    regime: dict
    features: dict
    as_of: datetime
    outcomes: dict  # horizon -> SimpleNamespace(realised, market, resolved_at, day)
    publication_precision: str = UNKNOWN


@dataclass(frozen=True)
class Trade:
    """A directional prediction whose horizon has ended. Returns are fractions."""
    entity_id: str
    day: str  # of the entry
    horizon: str
    event_type: str
    sign: int
    expected: float
    confidence: float
    realised: float
    market: float
    as_of: datetime
    resolved_at: datetime
    sigma: float = 0.0  # usual move the prediction stated; 0 if unknown

    def net(self, cost: float) -> float:
        """Return of the position beyond that of the market, after costs."""
        return self.sign * (self.realised - self.market) - cost


def load_bars(db: Session) -> dict[str, pd.DataFrame]:
    """Stored daily bars of every ticker."""
    frame = pd.DataFrame(
        db.execute(select(MarketData.ticker, MarketData.timestamp, MarketData.close)).all(),
        columns=["ticker", "timestamp", "Close"],
    )
    bars = {}
    for ticker, rows in frame.groupby("ticker"):
        index = pd.DatetimeIndex(pd.to_datetime(rows["timestamp"], utc=True))
        history = normalize_daily_bars(pd.DataFrame({"Close": rows["Close"].to_numpy()}, index=index))
        if history is not None:
            bars[ticker] = history.sort_index()
    return bars


def closes_by_day(bars: pd.DataFrame, now: datetime) -> pd.Series:
    """Final closes by calendar day at the exchange."""
    bars = completed_bars(bars, now)
    return pd.Series(bars["Close"].to_numpy(), index=(bars.index + SESSION_CLOSE).normalize())


def market_return(closes: pd.Series, entry_day: date, exit_day: date) -> float | None:
    """Return of the market over the days a position was held.

    Counted in sessions of its own, the market had moved for another period whenever
    only one of the two exchanges had a holiday. None without a close for these days.
    """
    entry, last = pd.Timestamp(entry_day), pd.Timestamp(exit_day)
    if closes.empty or entry < closes.index[0] or last > closes.index[-1]:
        return None
    before, after = (float(closes.iloc[closes.index.searchsorted(day, side="right") - 1]) for day in (entry, last))
    return after / before - 1


def timing_of(news: RawNews) -> str:
    metadata = news.metadata_
    if isinstance(metadata, dict) and PUBLICATION_PRECISION in metadata:
        precision = metadata[PUBLICATION_PRECISION]
        return precision if precision in (TIMESTAMP, DATE, UPDATED, OBSERVED) else UNKNOWN
    return DATE if google_date_only(news.source, news.published_at) else UNKNOWN


def known_at(news: RawNews) -> datetime:
    """When an article was public for certain.

    The search of Google News dates old articles to midnight in California: the
    day is right, the time is not. Buying at the close of that day would use news
    of the evening, so such an article counts from the end of its day.
    """
    precision = timing_of(news)
    if precision == DATE and google_date_only(news.source, news.published_at):
        local = news.published_at.astimezone(GOOGLE_NEWS_TIME)
        return (local + timedelta(days=1)).astimezone(UTC)  # wall clock, also when it changes
    metadata = news.metadata_
    if (news.fetched_at is not None and isinstance(metadata, dict) and PUBLICATION_PRECISION in metadata
            and precision != TIMESTAMP):
        return max(news.published_at, news.fetched_at)
    return news.published_at


def load_samples(
    db: Session, start: datetime | None = None, end: datetime | None = None,
    delay_minutes: int = DEFAULT_DELAY_MINUTES, now: datetime | None = None, *, exact_time: bool = False,
) -> tuple[list[Sample], dict]:
    """Articles published in ``[start, end)`` with their later returns, oldest first.

    The second value counts what was left out and why.
    """
    stmt = (
        select(NewsEntityMapping, RawNews, ProcessedNews, Entity, DataQualityScore, SurpriseScore)
        .join(RawNews, RawNews.news_id == NewsEntityMapping.news_id)
        .join(ProcessedNews, ProcessedNews.news_id == NewsEntityMapping.news_id)
        .join(Entity, Entity.entity_id == NewsEntityMapping.entity_id)
        .outerjoin(DataQualityScore, DataQualityScore.news_id == NewsEntityMapping.news_id)
        .outerjoin(SurpriseScore, SurpriseScore.news_id == NewsEntityMapping.news_id)
        .where(NewsEntityMapping.entity_id.in_(predictable_entity_ids()))
        .order_by(RawNews.published_at, NewsEntityMapping.mapping_id)
    )
    if start:
        stmt = stmt.where(RawNews.published_at >= start)
    if end:
        stmt = stmt.where(RawNews.published_at < end)

    bars = load_bars(db)
    market = closes_by_day(bars[BENCHMARK], now or datetime.now(UTC)) if BENCHMARK in bars else None
    engineer = FeatureEngineer(db)
    engineer._price_history = defaultdict(lambda: None, bars)
    impact_agent = ImpactScoringAgent()
    delay = timedelta(minutes=delay_minutes)

    samples, left_out, seen = [], defaultdict(int), set()
    for mapping, news, processed, entity, quality, _surprise in db.execute(stmt):
        if mapping.mapping_id in seen:  # an article can have two rows of one kind
            continue
        seen.add(mapping.mapping_id)
        precision = timing_of(news)
        if exact_time and precision != TIMESTAMP:
            left_out["publication time unavailable"] += 1
            continue
        as_of = known_at(news) + delay
        history = bars.get(mapping.entity_id)
        if history is None or market is None or naive_utc(as_of) < history.index[0]:
            left_out["no prices"] += 1
            continue

        outcomes = {}
        for horizon, sessions in HORIZON_SESSIONS.items():
            result = forward_return(history, as_of, sessions, now)
            if result is None:
                continue
            exit_day = (naive_utc(result.resolved_at) - BAR_LENGTH + SESSION_CLOSE).date()
            benchmark = market_return(market, result.entry_day, exit_day)
            if benchmark is not None:
                outcomes[horizon] = SimpleNamespace(
                    realised=result.fraction, market=benchmark, resolved_at=result.resolved_at,
                    day=result.entry_day.isoformat())
        if not outcomes:
            left_out["horizon still open"] += 1
            continue

        surprise_factor = impact_agent._get_surprise_factor(db, mapping.news_id)
        regime = _regime_at(bars, as_of)
        placeholder = ImpactScore(news_id=mapping.news_id, entity_id=mapping.entity_id,
                                  impact_score=0.0, impact_breakdown={})
        samples.append(Sample(
            rows=_Rows(news, processed, entity, quality),
            mapping=mapping,
            surprise_factor=surprise_factor if mapping.exposure_type == "direct" else 1.0,
            regime=regime,
            features=engineer.extract_features_for_prediction(
                mapping.entity_id, mapping.news_id, as_of, placeholder),
            as_of=as_of,
            outcomes=outcomes,
            publication_precision=precision,
        ))
    # Some articles count from later than their date, see known_at()
    samples.sort(key=lambda sample: sample.as_of)
    return samples, dict(left_out)


def _regime_at(bars: dict[str, pd.DataFrame], as_of: datetime) -> dict:
    """The market regime the live detection would have seen from earlier closes."""
    detector = RegimeDetectionAgent.__new__(RegimeDetectionAgent)
    closes, vix = (
        completed_bars(bars[symbol], as_of)["Close"] if symbol in bars else pd.Series(dtype=float)
        for symbol in (BENCHMARK, VOLATILITY_INDEX))
    if closes.empty:
        return {"volatility": "normal", "trend": "neutral", "risk_appetite": "neutral"}
    price, level = float(closes.iloc[-1]), float(vix.iloc[-1]) if len(vix) else 20.0
    average = float(closes.tail(200).mean()) if len(closes) >= 200 else price
    breadth = 0.0
    if len(closes) > 20:
        move = price - float(closes.iloc[-21])
        breadth = float((move > 0) - (move < 0))
    return {
        "volatility": detector._classify_volatility(level),
        "trend": detector._classify_trend(price, average),
        "risk_appetite": detector._classify_risk_appetite(level, breadth),
    }


def replay(
    samples: list[Sample], parameters: dict[str, float] | None = None,
    delay_minutes: int = DEFAULT_DELAY_MINUTES,
) -> list[Trade]:
    """Predictions the live agents make with these parameters, oldest first.

    Several articles on one company that are traded at the same close are one event:
    only the first counts. News of a weekend would otherwise be up to four equal trades.
    Calls of "flat" are no trades.
    """
    values = default_parameters() | (parameters or {})
    impact_agent = _ReplayImpactAgent(
        delay_minutes / 60, (sample.mapping.entity_id for sample in samples))
    predictor = PredictionAgent.__new__(PredictionAgent)  # loads no trained models:
    predictor.models = {}  # they may have been trained on these very articles
    agents = {"impact": impact_agent, "prediction": predictor}
    for name, (owner, attribute, key, _, _) in PARAMETERS.items():
        if owner not in agents:
            continue
        agent = agents[owner]
        value = values[name] if key is None else {**getattr(agent, attribute), key: values[name]}
        setattr(agent, attribute, value)

    trades, taken = [], set()
    for sample in samples:
        mapping = sample.mapping
        result = impact_agent._calculate_impact(
            sample.rows, mapping.news_id, mapping.entity_id, sample.regime,
            sample.surprise_factor, relevance=impact_agent._relevance(mapping))
        if result is None or result["impact_score"] < values["threshold"]:
            continue
        features = dict(sample.features)
        if mapping.sentiment is not None:
            features["sentiment_overall"] = mapping.sentiment
        # The live pipeline makes no prediction from such an article either
        if not features["sentiment_overall"] and sample.surprise_factor == 1.0:
            continue
        features["impact_score"] = result["impact_score"]
        features["news_age_hours"] = delay_minutes / 60

        for horizon, outcome in sample.outcomes.items():
            day = outcome.day
            if (mapping.entity_id, day, horizon) in taken:
                continue
            prediction = predictor._predict_with_heuristics(features, horizon)
            direction = direction_from_probabilities(prediction["direction_probabilities"])
            if direction == "flat" or prediction["confidence"] < values["min_confidence"]:
                continue
            taken.add((mapping.entity_id, day, horizon))
            trades.append(Trade(
                entity_id=mapping.entity_id, day=day, horizon=horizon,
                event_type=sample.rows.get(ProcessedNews, None).event_type or "other",
                sign=1 if direction == "up" else -1,
                expected=prediction["expected_return"]["mean"], confidence=prediction["confidence"],
                realised=outcome.realised, market=outcome.market,
                as_of=sample.as_of, resolved_at=outcome.resolved_at,
                sigma=prediction["expected_return"].get("sigma") or 0.0,
            ))
    return trades


def days_needed(horizon: str) -> int:
    """Days with trades it takes for a verdict."""
    return max(MIN_DAYS, MIN_PERIODS * HORIZON_SESSIONS[horizon])


def _interval(values_by_day: dict[str, list[float]], horizon: str, tests: int = 1) -> tuple[float, float]:
    """95% interval of the mean.

    Draws whole days, as trades of one day move together, and as many neighbouring ones
    as the horizon has sessions, as their returns overlap. Drawn one by one, prices
    without any edge got a verdict in 40% of the cases over 20 sessions.

    With ``tests`` results to choose from, the interval widens so that all of them
    together leave zero out by chance in 5% of the cases, not each of them.
    """
    days = [(sum(values), len(values)) for _, values in sorted(values_by_day.items())]
    block = min(HORIZON_SESSIONS[horizon], max(len(days) // MIN_PERIODS, 1))
    rng = random.Random(7)  # the same data must give the same answer
    means = []
    for _ in range(BOOTSTRAP_ROUNDS):
        starts = [rng.randrange(len(days)) for _ in range(math.ceil(len(days) / block))]
        drawn = [days[(start + n) % len(days)] for start in starts for n in range(block)][:len(days)]
        means.append(sum(total for total, _ in drawn) / sum(count for _, count in drawn))
    means.sort()
    low, high = means[int(0.025 * len(means))], means[int(0.975 * len(means)) - 1]
    # A few blocks say little about how much blocks differ
    center = sum(total for total, _ in days) / sum(count for _, count in days)
    widen = float(student_t.ppf(1 - 0.025 / max(tests, 1), max(len(days) / block - 1, 1))) / 1.96
    return center - (center - low) * widen, center + (high - center) * widen


def _by_day(trades: list[Trade], value) -> dict[str, list[float]]:
    days = defaultdict(list)
    for trade in trades:
        days[trade.day].append(value(trade))
    return days


def summarize(trades: list[Trade], cost_bps: float = DEFAULT_COST_BPS, tests: int = 1) -> dict[str, dict]:
    """Scorecard per horizon. Returns are in basis points per trade.

    ``net_bps`` is the return beyond the market after costs and decides whether
    the signal is worth anything. ``always_up`` is the hit rate of a buyer of
    everything, which a good hit rate has to beat. ``tests`` is the number of
    scorecards the best is chosen from, see :func:`_interval`.
    """
    cards = {}
    for horizon in HORIZON_SESSIONS:
        chosen = [trade for trade in trades if trade.horizon == horizon]
        if not chosen:
            cards[horizon] = {"trades": 0, "days": 0, "verdict": "no data"}
            continue
        net = _by_day(chosen, lambda trade: trade.net(cost_bps / 10_000) * 10_000)
        low, high = _interval(net, horizon, tests)
        results = [value for values in net.values() for value in values]
        average = mean(results)
        gains, losses = [value for value in results if value > 0], [value for value in results if value <= 0]
        hits = [trade.sign * trade.realised > 0 for trade in chosen]
        inside = [abs(trade.realised - trade.expected) <= Z_P95 * trade.sigma for trade in chosen if trade.sigma > 0]
        if not _enough({"trades": len(chosen), "days": len(net)}, horizon):
            verdict = "too little data"
        elif low > 0:
            verdict = "better than the market"
        elif high < 0:
            verdict = "worse than the market"
        else:
            verdict = "no evidence of an edge"
        cards[horizon] = {
            "trades": len(chosen), "days": len(net),
            "long_share": round(mean(trade.sign > 0 for trade in chosen), 3),
            "hit_rate": round(mean(hits), 3),
            "always_up": round(mean(trade.realised > 0 for trade in chosen), 3),
            "gross_bps": round(mean(trade.sign * trade.realised for trade in chosen) * 10_000, 1),
            "net_bps": round(average, 1),
            "net_bps_low": round(low, 1), "net_bps_high": round(high, 1),
            # Spreads widen and fills slip when it matters: an edge has to survive that
            "net_bps_double_costs": round(average - cost_bps, 1),
            "mean_gain_bps": round(mean(gains), 1) if gains else None,
            "mean_loss_bps": round(mean(losses), 1) if losses else None,
            "rank_ic": _rank_correlation(chosen),
            "brier": round(mean((trade.confidence - hit) ** 2
                                for trade, hit in zip(chosen, hits, strict=True)), 4),
            # Of someone who states the hit rate for every trade; a useful confidence is below
            "brier_reference": round(mean(hits) * (1 - mean(hits)), 4),
            # Of the range that should hold nine returns of ten. Flat band, sizes and stops
            # follow from the same volatility, and are too narrow if this is well below 0.9
            "interval_coverage": round(mean(inside), 3) if inside else None,
            "verdict": verdict,
        }
    return cards


def _rank_correlation(trades: list[Trade]) -> float | None:
    """Spearman correlation of expected and realised returns beyond the market."""
    expected = pd.Series([trade.expected for trade in trades]).rank()
    realised = pd.Series([trade.realised - trade.market for trade in trades]).rank()
    if len(trades) < 3 or expected.nunique() < 2 or realised.nunique() < 2:
        return None
    return round(float(expected.corr(realised)), 3)


def by_event_type(trades: list[Trade], horizon: str, cost_bps: float = DEFAULT_COST_BPS) -> dict:
    """Trades, hit rate and mean net return per event type."""
    groups = defaultdict(list)
    for trade in trades:
        if trade.horizon == horizon:
            groups[trade.event_type].append(trade)
    return {
        event: {
            "trades": len(group),
            "hit_rate": round(mean(trade.sign * trade.realised > 0 for trade in group), 3),
            "net_bps": round(mean(trade.net(cost_bps / 10_000) for trade in group) * 10_000, 1),
        }
        for event, group in sorted(groups.items(), key=lambda item: -len(item[1]))
    }


def by_day(trades: list[Trade], horizon: str, cost_bps: float = DEFAULT_COST_BPS) -> list[dict]:
    """Mean net return of the trades of each day, oldest first."""
    days = _by_day([trade for trade in trades if trade.horizon == horizon],
                   lambda trade: trade.net(cost_bps / 10_000) * 10_000)
    return [{"day": day, "trades": len(values), "net_bps": round(mean(values), 1)}
            for day, values in sorted(days.items())]


def before_holdout(trades: list[Trade], holdout_start: datetime) -> list[Trade]:
    """Trades that were over when the holdout began. Later ones share its prices."""
    return [trade for trade in trades if trade.resolved_at <= holdout_start]


def tune(
    samples: list[Sample], grid: dict[str, list[float]], horizon: str, holdout_start: datetime,
    cost_bps: float = DEFAULT_COST_BPS, delay_minutes: int = DEFAULT_DELAY_MINUTES,
) -> dict:
    """Compare all combinations on the time before the holdout, best first.

    Ranked by the lower end of the interval, which favours many trades over a
    few lucky ones; combinations with too little data come last. The intervals widen
    with the number of combinations, or the best of many would look good by chance. ``thirds_better`` counts in how many thirds of the period a
    combination beats the live parameters; less than 3 points to luck.
    """
    def evaluate(parameters):
        trades = before_holdout(replay(samples, parameters, delay_minutes), holdout_start)
        return [trade for trade in trades if trade.horizon == horizon]

    combinations = expand_grid(grid)
    live = evaluate({})
    thirds = _thirds(samples)
    cost = cost_bps / 10_000
    results = []
    for parameters in combinations:
        trades = evaluate(parameters)
        card = summarize(trades, cost_bps, len(combinations))[horizon]
        better = sum(
            bool(ours) and (not base or mean(t.net(cost) for t in ours) > mean(t.net(cost) for t in base))
            for ours, base in (
                ([t for t in trades if start <= t.as_of < end], [t for t in live if start <= t.as_of < end])
                for start, end in thirds)
        )
        results.append({"parameters": parameters, "thirds_better": better, **card})
    results.sort(key=lambda row: (_enough(row, horizon), row.get("net_bps_low", -math.inf)), reverse=True)
    live_card = summarize(live, cost_bps)[horizon]
    # Worth a look at the holdout; None tells a caller to change nothing
    recommended = next((
        row["parameters"] for row in results
        if _enough(row, horizon) and row["thirds_better"] == 3
        and row["net_bps_low"] > live_card.get("net_bps_low", -math.inf)), None)
    return {"horizon": horizon, "live": live_card, "combinations": len(combinations),
            "recommended": recommended, "results": results}


def _enough(card: dict, horizon: str) -> bool:
    return card["trades"] >= MIN_TRADES and card["days"] >= days_needed(horizon)


def _thirds(samples: list[Sample]) -> list[tuple[datetime, datetime]]:
    if not samples:
        return []
    first, last = samples[0].as_of, samples[-1].as_of + timedelta(seconds=1)
    step = (last - first) / 3
    return [(first + step * n, first + step * (n + 1) if n < 2 else last) for n in range(3)]


def compare(
    samples: list[Sample], parameters: dict[str, float],
    cost_bps: float = DEFAULT_COST_BPS, delay_minutes: int = DEFAULT_DELAY_MINUTES,
) -> dict[str, dict]:
    """Scorecards of the live and the given parameters, and the daily difference.

    Both trade the same market on the same days, so their difference is far less
    noisy than either result. A day without trades counts as zero.
    """
    live, changed = replay(samples, {}, delay_minutes), replay(samples, parameters, delay_minutes)
    cards_live, cards_changed = summarize(live, cost_bps), summarize(changed, cost_bps)
    cost = cost_bps / 10_000
    result = {}
    for horizon in HORIZON_SESSIONS:
        ours, base = (
            _by_day([t for t in trades if t.horizon == horizon], lambda t: t.net(cost) * 10_000)
            for trades in (changed, live))
        days = sorted(ours.keys() | base.keys())
        entry = {"live": cards_live[horizon], "changed": cards_changed[horizon]}
        if days:
            difference = {
                day: [(mean(ours[day]) if day in ours else 0.0) - (mean(base[day]) if day in base else 0.0)]
                for day in days}
            low, high = _interval(difference, horizon)
            entry["difference_bps"] = round(mean(value for (value,) in difference.values()), 1)
            entry["difference_low"], entry["difference_high"] = round(low, 1), round(high, 1)
            enough = len(days) >= days_needed(horizon) and cards_changed[horizon]["trades"] >= MIN_TRADES
            entry["verdict"] = ("too little data" if not enough else
                                "better" if low > 0 else "worse" if high < 0 else "no clear difference")
        else:
            entry["verdict"] = "no data"
        result[horizon] = entry
    return result


def holdout_start(days: int = DEFAULT_HOLDOUT_DAYS, now: datetime | None = None) -> datetime:
    """Begin of the time that is only for the final check."""
    moment = (now or datetime.now(UTC)) - timedelta(days=days)
    return moment.replace(hour=0, minute=0, second=0, microsecond=0)
