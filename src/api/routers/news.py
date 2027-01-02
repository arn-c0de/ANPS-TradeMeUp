"""API endpoints for news."""
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from src.api.database import ApiSession
from src.api.date_range import DateBound, range_bounds
from src.api.parameters import DatabaseText
from src.models.data_quality import DataQualityScore
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.utils.json_helpers import ensure_dict

router = APIRouter(prefix="/news", tags=["news"])


class NewsResponse(BaseModel):
    """Response model for news."""
    news_id: str
    source: str
    title: str
    published_at: datetime
    url: str
    quality_score: float | None = None
    event_type: str | None = None
    sentiment: dict | None = None

    model_config = ConfigDict(from_attributes=True)


@router.get("/", response_model=list[NewsResponse])
def list_news(
    db: ApiSession,
    source: Annotated[DatabaseText | None, Query(max_length=100, description="Filter by source")] = None,
    event_type: Annotated[DatabaseText | None, Query(max_length=50, description="Filter by event type")] = None,
    min_quality: Annotated[float, Query(ge=0.0, le=1.0, description="Minimum quality score")] = 0.6,
    start_date: Annotated[DateBound | None, Query(description="Start date")] = None,
    end_date: Annotated[DateBound | None, Query(description="End date (a plain date includes that day)")] = None,
    limit: Annotated[int, Query(ge=1, le=200, description="Maximum results")] = 50,
):
    """
    List news articles with optional filters.

    - **source**: Filter by news source
    - **event_type**: Filter by event type (earnings, m_and_a, etc.)
    - **min_quality**: Minimum quality score
    - **start_date**: Start date for filtering
    - **end_date**: End date for filtering
    - **limit**: Maximum number of results
    """
    start, end = range_bounds(start_date, end_date)
    stmt = (
        select(
            RawNews.news_id, RawNews.source, RawNews.title, RawNews.published_at, RawNews.url,
            DataQualityScore.quality_score, ProcessedNews.event_type, ProcessedNews.sentiment,
            ProcessedNews.news_id.label("processed_id"),
        )
        .outerjoin(DataQualityScore, RawNews.news_id == DataQualityScore.news_id)
        .outerjoin(ProcessedNews, RawNews.news_id == ProcessedNews.news_id)
    )

    # Apply filters
    if source:
        stmt = stmt.where(RawNews.source.contains(source, autoescape=True))

    if event_type:
        stmt = stmt.where(ProcessedNews.event_type == event_type)

    if min_quality > 0:
        stmt = stmt.where(DataQualityScore.quality_score >= min_quality)

    if start is not None:
        stmt = stmt.where(RawNews.published_at >= start)

    if end is not None:
        stmt = stmt.where(RawNews.published_at <= end)

    rows = db.execute(stmt.order_by(RawNews.published_at.desc(), RawNews.news_id).limit(limit))
    return [
        NewsResponse(
            news_id=str(news.news_id),
            source=news.source,
            title=news.title,
            published_at=news.published_at,
            url=news.url,
            quality_score=news.quality_score,
            event_type=news.event_type,
            sentiment=ensure_dict(news.sentiment, {}) if news.processed_id is not None else None,
        )
        for news in rows
    ]


@router.get("/{news_id}")
def get_news_detail(
    news_id: UUID,
    db: ApiSession
):
    """Get detailed information for a specific news article."""
    news = db.scalars(select(RawNews).where(RawNews.news_id == news_id)).first()

    if not news:
        raise HTTPException(status_code=404, detail="News article not found")

    # Get related data
    quality = db.scalars(
        select(DataQualityScore).where(DataQualityScore.news_id == news_id)
    ).first()

    processed = db.scalars(
        select(ProcessedNews).where(ProcessedNews.news_id == news_id)
    ).first()

    return {
        "news_id": str(news.news_id),
        "source": news.source,
        "title": news.title,
        "full_text": news.full_text,
        "url": news.url,
        "published_at": news.published_at,
        "fetched_at": news.fetched_at,
        "author": news.author,
        "quality_score": quality.quality_score if quality else None,
        "event_type": processed.event_type if processed else None,
        "event_subtype": processed.event_subtype if processed else None,
        "sentiment": processed.sentiment if processed else None,
        "summary_short": processed.summary_short if processed else None,
        "summary_medium": processed.summary_medium if processed else None,
        "key_facts": processed.key_facts if processed else None
    }
