"""API endpoints for entities."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.api.database import get_api_db
from src.api.parameters import DatabaseText
from src.models.entities import Entity, NewsEntityMapping
from src.models.raw_news import RawNews
from src.services.entity_queries import stands_for_something

router = APIRouter(prefix="/entities", tags=["entities"])


class EntityResponse(BaseModel):
    """Response model for entities."""
    entity_id: str
    entity_type: str
    entity_name: str
    # The ORM attribute is metadata_: Entity.metadata is SQLAlchemy's MetaData.
    metadata: dict | None = Field(None, validation_alias="metadata_")

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


@router.get("/", response_model=list[EntityResponse])
def list_entities(
    entity_type: DatabaseText | None = Query(None, max_length=20, description="Filter by type (company, sector, etc.)"),
    limit: int = Query(100, ge=1, le=500, description="Maximum results"),
    db: Session = Depends(get_api_db)
):
    """
    List all entities (companies, sectors, etc.).

    - **entity_type**: Filter by entity type (company, sector, index)
    - **limit**: Maximum number of results
    """
    stmt = select(Entity)

    if entity_type:
        stmt = stmt.where(Entity.entity_type == entity_type)

    entities = db.scalars(stmt.order_by(Entity.entity_id).limit(limit)).all()

    return [EntityResponse.model_validate(e) for e in entities]


@router.get("/{entity_id}")
def get_entity_detail(
    entity_id: Annotated[DatabaseText, Path(max_length=50)],
    db: Session = Depends(get_api_db)
):
    """Get detailed information for a specific entity."""
    entity = db.get(Entity, entity_id)

    if not entity:
        raise HTTPException(status_code=404, detail="Entity not found")

    # Count news mentions
    mention_count = db.scalar(
        select(func.count())
        .select_from(NewsEntityMapping)
        .where(NewsEntityMapping.entity_id == entity_id)
    )

    # Get recent news
    recent_news = db.execute(
        select(RawNews.news_id, RawNews.title, RawNews.published_at)
        .join(NewsEntityMapping, RawNews.news_id == NewsEntityMapping.news_id)
        .where(NewsEntityMapping.entity_id == entity_id)
        .order_by(RawNews.published_at.desc())
        .limit(10)
    ).all()

    return {
        "entity_id": entity.entity_id,
        "entity_type": entity.entity_type,
        "entity_name": entity.entity_name,
        "metadata": entity.metadata_,
        "total_news_mentions": mention_count,
        "recent_news": [
            {
                "news_id": str(n.news_id),
                "title": n.title,
                "published_at": n.published_at
            }
            for n in recent_news
        ]
    }


@router.get("/statistics/summary")
def get_entity_statistics(db: Session = Depends(get_api_db)):
    """Get entity statistics."""
    total = db.scalar(select(func.count()).select_from(Entity))

    by_type = db.execute(
        select(Entity.entity_type, func.count(Entity.entity_id).label('count'))
        .group_by(Entity.entity_type)
    ).all()

    # Top mentioned entities
    top_entities = db.execute(
        select(
            NewsEntityMapping.entity_id,
            Entity.entity_name,
            func.count(NewsEntityMapping.mapping_id).label('mentions'),
        )
        .join(Entity, NewsEntityMapping.entity_id == Entity.entity_id)
        .where(stands_for_something())
        .group_by(NewsEntityMapping.entity_id, Entity.entity_name)
        .order_by(func.count(NewsEntityMapping.mapping_id).desc())
        .limit(10)
    ).all()

    return {
        "total_entities": total,
        "by_type": dict(by_type),
        "top_mentioned": [
            {"entity_id": eid, "name": name, "mentions": mentions}
            for eid, name, mentions in top_entities
        ]
    }
