"""How much work each analysis still has to do. Used by the backfill script and the Control tab."""
from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.agents.entity_mapping_agent import entity_attempts_left
from src.agents.fact_verification_agent import worth_verifying
from src.agents.surprise_quantification_agent import surprise_pending
from src.models.analysis import FactVerification, ImpactScore, SurpriseScore
from src.models.data_quality import MIN_ANALYSIS_QUALITY, DataQualityScore
from src.models.entities import NewsEntityMapping
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.news_records import count_missing, is_recent


def _count_without_quality(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(select(RawNews).outerjoin(
        DataQualityScore, RawNews.news_id == DataQualityScore.news_id
    ).where(DataQualityScore.news_id.is_(None)).subquery()))


def _count_without_content(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(select(RawNews).join(
        DataQualityScore, RawNews.news_id == DataQualityScore.news_id
    ).where(
        DataQualityScore.quality_score >= MIN_ANALYSIS_QUALITY,
        is_recent(),
    ).outerjoin(
        ProcessedNews, RawNews.news_id == ProcessedNews.news_id
    ).where(ProcessedNews.news_id.is_(None)).subquery()))


# Phase of the backfill -> number of articles that wait for it
COUNT_PENDING: dict[str, Callable[[Session], int]] = {
    "quality": _count_without_quality,
    "content": _count_without_content,
    "entities": lambda db: count_missing(db, NewsEntityMapping, entity_attempts_left()),
    "surprises": lambda db: count_missing(db, SurpriseScore, surprise_pending()),
    # An article without a company or sector has nothing that could be scored
    "impact": lambda db: count_missing(
        db, ImpactScore, ProcessedNews.news_id.in_(select(NewsEntityMapping.news_id))),
    "facts": lambda db: count_missing(db, FactVerification, worth_verifying()),
}


def count_backlog(db: Session) -> dict[str, int]:
    """Open articles per phase. Predictions are missing: what is open there has no cheap count."""
    return {phase: count(db) for phase, count in COUNT_PENDING.items()}
