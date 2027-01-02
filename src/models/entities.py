"""Database models for entities and their relationships."""
import uuid

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from src.models.database import Base, utc_now
from src.models.types import GUID, ClippedString


class Entity(Base):
    """Model for entities (companies, sectors, people, etc.)."""

    __tablename__ = "entities"

    entity_id = Column(String(50), primary_key=True)  # Ticker or code
    entity_type = Column(String(20), nullable=False)  # company, sector, index, etc.
    entity_name = Column(ClippedString(200), nullable=False)
    metadata_ = Column("metadata", JSONB)  # Industry, market cap, etc. (renamed to avoid SQLAlchemy reserved name)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    def __repr__(self):
        return f"<Entity(id={self.entity_id}, name={self.entity_name})>"


class NewsEntityMapping(Base):
    """Model for mapping news articles to entities."""

    __tablename__ = "news_entity_mapping"

    mapping_id = Column(GUID, primary_key=True, default=uuid.uuid4)
    news_id = Column(GUID, ForeignKey('raw_news.news_id'), nullable=False)
    entity_id = Column(String(50), ForeignKey('entities.entity_id'), nullable=False)
    exposure_type = Column(ClippedString(20))  # direct, indirect, supply_chain
    confidence = Column(Float)  # 0-1
    mention_count = Column(Integer, default=1)
    # Effect of the article on this entity, -1 to 1. Empty if it was not judged
    # separately; the sentiment of the article applies then.
    sentiment = Column(Float)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    # Relationships
    news = relationship("RawNews", backref="entity_mappings")
    entity = relationship("Entity", backref="news_mappings")

    # Indexes
    __table_args__ = (
        Index('idx_mapping_news', 'news_id'),
        Index('idx_mapping_entity', 'entity_id', 'created_at'),
    )

    def __repr__(self):
        return f"<NewsEntityMapping(news={self.news_id}, entity={self.entity_id})>"


class EntityRelationship(Base):
    """Model for relationships between entities (supply chain, competition, etc.)."""

    __tablename__ = "entity_relationships"

    relationship_id = Column(GUID, primary_key=True, default=uuid.uuid4)
    entity_from = Column(String(50), ForeignKey('entities.entity_id'), nullable=False)
    entity_to = Column(String(50), ForeignKey('entities.entity_id'), nullable=False)
    relationship_type = Column(String(50), nullable=False)  # supplies, competes_with, etc.
    strength = Column(Float)  # 0-1
    metadata_ = Column("metadata", JSONB)  # Renamed to avoid SQLAlchemy reserved name
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    # Relationships
    from_entity = relationship("Entity", foreign_keys=[entity_from])
    to_entity = relationship("Entity", foreign_keys=[entity_to])

    def __repr__(self):
        return f"<EntityRelationship({self.entity_from} -> {self.entity_to}: {self.relationship_type})>"


class NewsRelation(Base):
    """What one article says about how one company acts on another."""

    __tablename__ = "news_relations"

    relation_id = Column(GUID, primary_key=True, default=uuid.uuid4)
    news_id = Column(GUID, ForeignKey('raw_news.news_id'), nullable=False)
    entity_from = Column(String(50), ForeignKey('entities.entity_id'), nullable=False)
    entity_to = Column(String(50), ForeignKey('entities.entity_id'), nullable=False)
    relation_type = Column(String(30), nullable=False)  # RELATION_TYPES in src/utils/news_relations.py
    effect = Column(Float)  # on the share price of entity_to, -1 to 1
    confidence = Column(Float)  # 0-1
    mechanism = Column(ClippedString(300))  # why it reaches entity_to
    evidence = Column(ClippedString(300))  # words of the article
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        UniqueConstraint('news_id', 'entity_from', 'entity_to', 'relation_type', name='uq_news_relation'),
        Index('idx_news_relations_created', 'created_at'),
    )

    def __repr__(self):
        return f"<NewsRelation({self.entity_from} -> {self.entity_to}: {self.relation_type})>"


class NewsTopic(Base):
    """A theme, commodity or country an article is about."""

    __tablename__ = "news_topics"

    news_id = Column(GUID, ForeignKey('raw_news.news_id'), primary_key=True)
    topic = Column(String(30), primary_key=True)  # key of TOPICS in src/utils/news_relations.py
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    def __repr__(self):
        return f"<NewsTopic(news={self.news_id}, topic={self.topic})>"
