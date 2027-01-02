"""Fill an empty database with invented news, predictions and a portfolio.

Only for scripts/dev/render_screenshots.sh; refuses any other database.
"""
import hashlib
import random
import uuid
from datetime import timedelta
from pathlib import Path

from prices import COMPANIES, history

from src.config.settings import VERSION
from src.models import (
    DataQualityScore,
    Entity,
    ImpactScore,
    MarketRegime,
    NewsEntityMapping,
    Prediction,
    PredictionOutcome,
    ProcessedNews,
    RawNews,
    SurpriseScore,
)
from src.models.analysis import FactVerification
from src.models.database import engine, get_scoped_session, utc_now
from src.models.entities import NewsRelation, NewsTopic
from src.models.portfolio import PortfolioAsset, PortfolioCash, PortfolioTransaction
from src.models.system_logs import SystemLog
from src.models.trading_simulation import TradingSimulation
from src.utils.prediction_math import normal_return_distribution

ARTICLES, PREDICTIONS, LOG_LINES = 900, 420, 300
SOURCES = ["Demo Wire", "Sample Markets", "Example Finance", "Mock Business Daily"]
HEADLINES = [  # text, event type, sentiment
    ("{} beats quarterly earnings expectations as margins widen", "earnings", 0.7),
    ("{} raises full-year guidance after strong demand", "guidance", 0.75),
    ("Regulators open review of {} pricing practices", "regulatory", -0.6),
    ("{} introduces a new product line for enterprise customers", "product", 0.45),
    ("Analysts lower price target for {} on slowing growth", "guidance", -0.55),
    ("{} in talks to acquire a smaller rival", "m_and_a", 0.2),
    ("{} reports flat revenue and keeps its outlook", "earnings", 0.0),
    ("{} opens second production site ahead of schedule", "product", 0.5),
    ("{} delays product launch to the second half", "product", -0.5),
    ("{} agrees to sell its logistics unit", "m_and_a", 0.1),
    ("Quarterly loss at {} is larger than expected", "earnings", -0.7),
    ("{} receives approval for its main product", "regulatory", 0.65),
    ("{} shares little changed after investor day", "guidance", 0.05),
]
RELATIONS = [  # from, to, type, effect on the share price of "to"
    ("AURS", "NWRB", "supplies", 0.5), ("VRDA", "AURS", "supplies", 0.4),
    ("NWRB", "CRVL", "partners_with", 0.5), ("LMTA", "NWRB", "competes_with", -0.4),
    ("CRVL", "QNTA", "supplies", 0.3), ("ORBT", "QNTA", "supplies", 0.4),
    ("STRL", "BLPK", "invests_in", 0.5), ("BLPK", "VRDA", "affects", -0.3),
    ("LMTA", "HLXM", "partners_with", 0.3),
]
HORIZONS = {"1d": (1, 1), "5d": (5, 7), "20d": (20, 28)}  # sessions, calendar days
DRIVERS = {"news_sentiment": 0.34, "impact_score": 0.27, "momentum_5d": 0.18,
           "market_regime": 0.12, "volume_ratio": 0.09}
HOLDINGS = {"NWRB": 30, "AURS": 45, "HLXM": 20, "VRDA": 60, "BLPK": 35}
ITERATION = [  # level, source, component, message
    ("INFO", "ingestion", "IngestionAgent", "Fetched 42 articles from 6 feeds"),
    ("SUCCESS", "ingestion", "IngestionAgent", "Stored 18 new articles, 24 duplicates skipped"),
    ("INFO", "agent", "DataQualityAgent", "Scored 18 articles, average quality 0.81"),
    ("INFO", "agent", "ContentUnderstandingAgent", "Analysed 18 articles in 2 batches"),
    ("INFO", "agent", "EntityMappingAgent", "Mapped 31 entities"),
    ("INFO", "agent", "ImpactScoringAgent", "Calculated 31 impact scores"),
    ("WARNING", "agent", "SurpriseQuantificationAgent", "No consensus estimate for 2 articles"),
    ("SUCCESS", "agent", "PredictionAgent", "Created 9 predictions"),
    ("SUCCESS", "simulation", "TradingSimulator", "Simulated 9 trades"),
    ("SUCCESS", "pipeline", "pipeline", "COMPLETED iteration, next run in 5 minutes"),
]


def add_news(db, now) -> list[tuple]:
    """Articles with their analysis, more of them the newer: (id, ticker, time, sentiment)."""
    articles = []
    for number in range(ARTICLES):
        ticker = random.choice(list(COMPANIES))
        headline, event, mood = random.choice(HEADLINES)
        when, news_id = now - timedelta(hours=random.random() ** 2.2 * 700), uuid.uuid4()
        articles.append((news_id, ticker, when, mood))
        db.add(RawNews(
            news_id=news_id, source=random.choice(SOURCES), published_at=when, fetched_at=when, created_at=when,
            title=headline.format(COMPANIES[ticker][0]), full_text="Made-up sample text. " * 40, language="en",
            url=f"https://example.com/{number}", content_hash=hashlib.sha256(str(number).encode()).hexdigest()))
        db.flush()
        add_analysis(db, news_id, ticker, when, event, mood)
    return articles


def add_analysis(db, news_id, ticker, when, event, mood) -> None:
    sentiment = max(-0.95, min(0.95, random.gauss(mood, 0.15)))
    db.add_all([
        ProcessedNews(
            news_id=news_id, summary_short="Made-up summary.", summary_medium="Made-up summary of the article.",
            key_facts=[{"fact": "Revenue up 8%", "confidence": 0.9}], event_type=event, confidence=0.8,
            sentiment={"overall": sentiment, "confidence": 0.8}, processing_timestamp=when),
        NewsEntityMapping(news_id=news_id, entity_id=ticker, exposure_type="direct", confidence=0.9, created_at=when),
        ImpactScore(news_id=news_id, entity_id=ticker, impact_score=random.random() * 0.8, confidence=0.7,
                    time_horizon="short_term", created_at=when),
        DataQualityScore(news_id=news_id, quality_score=random.uniform(0.4, 1), validation_flags={},
                         quality_issues=[], source_reliability_score=0.8),
        NewsTopic(news_id=news_id, topic=COMPANIES[ticker][2], created_at=when),
    ])
    if random.random() < 0.3:
        db.add(FactVerification(news_id=news_id, claims_verified=[], credibility_score=0.8, verified_at=when))
    if random.random() < 0.2:
        db.add(SurpriseScore(news_id=news_id, metric="earnings_per_share", actual=1.2, consensus=1.1, created_at=when))
    if random.random() < 0.35:
        source, target, kind, effect = random.choice([r for r in RELATIONS if ticker in r[:2]])
        db.add(NewsRelation(
            news_id=news_id, entity_from=source, entity_to=target, relation_type=kind, confidence=0.8,
            effect=effect + random.gauss(0, 0.1), mechanism="Made-up example.", evidence="Made-up example.",
            created_at=when))
        if random.random() < 0.4:
            db.add(NewsEntityMapping(news_id=news_id, entity_id=target if source == ticker else source,
                                     exposure_type="indirect", confidence=0.7, created_at=when))


def add_prediction(db, now, article) -> None:
    """A prediction from an article with its simulated trade, and mostly with a result."""
    news_id, ticker, when, mood = article
    horizon = random.choice(["1d", "5d", "5d", "20d"])
    sessions, days = HORIZONS[horizon]
    up = max(0.08, min(0.9, 0.5 + mood * 0.4 + random.gauss(0, 0.08)))
    flat = (1 - up) * 0.3
    down = 1 - up - flat
    mean = (up - down) * 3
    confidence, actual = random.uniform(0.4, 0.92), random.gauss(mean * 0.55, 1.6)
    prediction = Prediction(
        prediction_id=uuid.uuid4(), entity_id=ticker, timestamp=when, created_at=when, horizon=horizon,
        direction_probabilities={"up": up, "flat": flat, "down": down},
        expected_return=normal_return_distribution(mean, 1.8 * sessions ** 0.5, True),
        confidence=confidence, calibrated_confidence=confidence * 0.9,
        key_drivers=[{"driver": name, "importance": share} for name, share in DRIVERS.items()],
        model_contributions={"xgboost": 0.6, "llm": 0.4}, model_version=f"v{VERSION}",
        related_news_ids=[str(news_id)])
    db.add(prediction)
    db.flush()
    if random.random() < 0.7:
        end = when + timedelta(days=days)
        ended = end < now
        db.add(PredictionOutcome(
            prediction_id=prediction.prediction_id, actual_return=actual, error=actual - mean,
            direction_correct=actual * mean > 0, within_confidence_interval=True, created_at=when,
            evaluation_timestamp=min(now, when + timedelta(days=1)),
            horizon_return=actual if ended else None, horizon_correct=actual * mean > 0 if ended else None,
            horizon_resolved_at=end if ended else None))
    size, stop, reward = random.uniform(1.5, 5), random.uniform(1.8, 4.5), random.uniform(1.4, 2.8)
    db.add(TradingSimulation(
        prediction_id=prediction.prediction_id, entity_id=ticker, horizon=horizon, created_at=when,
        decision="buy" if mean > 0.6 else "sell" if mean < -0.6 else "hold",
        expected_return_pct=mean, actual_return_pct=actual, divergence_pct=mean - actual,
        risk_score=random.uniform(0.15, 0.8), confidence=confidence, calibrated_confidence=confidence * 0.9,
        transaction_cost_bps=random.uniform(3, 14), overnight_cost_bps=2, borrow_cost_bps=0,
        position_size_pct=size, position_value_usd=size * 1000, stop_loss_price=180, stop_loss_pct=stop,
        stop_loss_type="atr_based", take_profit_price=210, take_profit_pct=stop * reward, risk_reward_ratio=reward))


def add_portfolio(db, now) -> None:
    for ticker, quantity in HOLDINGS.items():
        name, sector, _ = COMPANIES[ticker]
        bought = history(ticker, "1y").iloc[-140]
        db.add(PortfolioAsset(symbol=ticker, name=name, asset_type="EQUITY", sector=sector, prediction_ticker=ticker))
        db.flush()
        db.add(PortfolioTransaction(
            symbol=ticker, broker="Demo Broker", kind="buy", traded_on=bought.name.date(), quantity=quantity,
            price=round(float(bought.Close), 2), fee=1, currency="USD"))
    db.add(PortfolioCash(broker="Demo Broker", currency="EUR", amount=5000))


def add_logs(db, now) -> None:
    """Log entries, in the table and in the file that Agent Activity shows."""
    lines = []
    for number in range(LOG_LINES):
        level, source, component, message = ITERATION[-1 - number % len(ITERATION)]
        when = now - timedelta(seconds=number * 31 + 40)
        db.add(SystemLog(timestamp=when, level=level, source=source, component=component, message=message))
        lines.append(f"[{when.astimezone():%Y-%m-%d %H:%M:%S}] {level}: {component}: {message}")
    Path("logs/pipeline_activity.log").write_text("\n".join(reversed(lines[:60])) + "\n")


def main() -> None:
    if engine.url.database != "screenshots" or engine.url.username != "demo":
        raise SystemExit("Only for the temporary database of scripts/dev/render_screenshots.sh")
    random.seed(11)
    now = utc_now()
    with get_scoped_session() as db:
        for ticker, (name, sector, _) in COMPANIES.items():
            db.add(Entity(entity_id=ticker, entity_type="company", entity_name=name, metadata_={"sector": sector}))
        db.add(MarketRegime(timestamp=now, regime_probabilities={}, regime={
            "volatility": "medium", "trend": "bull", "risk_appetite": "risk_on", "liquidity": "normal"}))
        db.flush()
        articles = add_news(db, now)
        for _ in range(PREDICTIONS):
            add_prediction(db, now, random.choice(articles))
        add_portfolio(db, now)
        add_logs(db, now)


if __name__ == "__main__":
    main()
