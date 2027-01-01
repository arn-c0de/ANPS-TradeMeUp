"""Entity lookups shared by several agents."""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.models.entities import Entity, NewsEntityMapping


def most_mentioned_companies(db: Session, limit: int) -> list[str]:
    """Entity ids of the companies named in the most news mappings, most mentioned first."""
    return list(db.scalars(
        select(NewsEntityMapping.entity_id)
        .join(Entity, NewsEntityMapping.entity_id == Entity.entity_id)
        .where(Entity.entity_type == 'company')
        .group_by(NewsEntityMapping.entity_id)
        .order_by(func.count(NewsEntityMapping.mapping_id).desc())
        .limit(limit)
    ))
