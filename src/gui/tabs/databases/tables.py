"""Databases tab: tables of the export, in an order that satisfies the foreign keys."""

from sqlalchemy import inspect

from src.models.analysis import (
    FactVerification,
    ImpactScore,
    MarketRegime,
    SignalDecayModel,
    SurpriseScore,
)
from src.models.chart_overlays import ChartOverlay
from src.models.data_quality import DataQualityScore
from src.models.entities import (
    Entity,
    EntityRelationship,
    NewsEntityMapping,
    NewsRelation,
    NewsTopic,
)
from src.models.news_fingerprint import NewsFingerprint
from src.models.predictions import BacktestResult, MarketData, Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation

# FK-safe insertion order (parents before children)
_TABLE_ORDER_EXPORT = [
    "raw_news", "news_fingerprints", "entities",
    "market_regimes", "backtest_results", "market_data", "chart_overlays",
    "processed_news", "data_quality_scores",
    "news_entity_mapping", "entity_relationships", "news_relations", "news_topics",
    "impact_scores", "surprise_scores", "fact_verifications", "signal_decay_models",
    "predictions", "prediction_outcomes", "trading_simulations",
]


_MODEL_MAP = {
    "raw_news": RawNews,
    "news_fingerprints": NewsFingerprint,
    "entities": Entity,
    "market_regimes": MarketRegime,
    "backtest_results": BacktestResult,
    "market_data": MarketData,
    "chart_overlays": ChartOverlay,
    "processed_news": ProcessedNews,
    "data_quality_scores": DataQualityScore,
    "news_entity_mapping": NewsEntityMapping,
    "entity_relationships": EntityRelationship,
    "news_relations": NewsRelation,
    "news_topics": NewsTopic,
    "impact_scores": ImpactScore,
    "surprise_scores": SurpriseScore,
    "fact_verifications": FactVerification,
    "signal_decay_models": SignalDecayModel,
    "predictions": Prediction,
    "prediction_outcomes": PredictionOutcome,
    "trading_simulations": TradingSimulation,
}


# Per-model column whitelist — built once at import time, prevents mass-assignment
_MODEL_COLUMNS: dict[str, frozenset] = {
    tbl: frozenset(c.name for c in model.__table__.columns)
    for tbl, model in _MODEL_MAP.items()
}


# Column name -> mapped attribute name. They differ for the "metadata" columns,
# which are mapped as metadata_ because Model.metadata is SQLAlchemy's MetaData.
_COLUMN_ATTRS: dict[str, dict[str, str]] = {
    tbl: {attr.columns[0].name: attr.key for attr in inspect(model).column_attrs}
    for tbl, model in _MODEL_MAP.items()
}
