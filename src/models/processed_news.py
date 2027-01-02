"""Database model for processed news with NLP analysis."""
from sqlalchemy import Column, DateTime, Float, ForeignKey, Index, Text, case, cast, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import deferred, relationship

from src.models.database import Base, utc_now
from src.models.types import GUID, ClippedString

# In llm_metadata: the entities that the content analysis found, for the entity mapping
ENTITIES_KEY = "entities"


class ProcessedNews(Base):
    """Model for storing NLP-processed news articles."""

    __tablename__ = "processed_news"

    news_id = Column(GUID, ForeignKey('raw_news.news_id'), primary_key=True)
    summary_short = Column(Text)  # 1 sentence
    summary_medium = Column(Text)  # 2-3 sentences
    key_facts = Column(JSONB)  # List of extracted facts with confidence
    sentiment = Column(JSONB)  # Overall sentiment with confidence
    event_type = Column(ClippedString(50))  # earnings, M&A, regulation, etc.
    event_subtype = Column(ClippedString(100))  # More specific classification
    confidence = Column(Float)  # Model confidence 0-1
    # Embeddings are currently stored as JSON arrays to match the live schema.
    # This keeps Docker/bootstrap installs stable across environments.
    embedding = deferred(Column(JSONB))
    llm_metadata = Column(JSONB)  # Model version, tokens, etc.
    processing_timestamp = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    # Relationships
    news = relationship("RawNews", backref="processed")

    # Indexes
    __table_args__ = (
        Index('idx_processed_news_time', 'processing_timestamp'),
    )

    def __repr__(self):
        return f"<ProcessedNews(id={self.news_id}, event_type={self.event_type})>"


# An overall score beyond this, in either direction, counts as positive or negative
SENTIMENT_THRESHOLD = 0.3


def analysis_failed_sql():
    """Whether the model gave no usable answer; such a row only holds placeholders."""
    return func.coalesce(ProcessedNews.llm_metadata["fallback"].astext, "") == "true"


def sentiment_overall_sql():
    """The overall sentiment score as a SQL expression.

    NULL for a failed analysis, whose 0.0 is no neutral mood, and unless
    ``sentiment`` is an object with a numeric ``overall``. The CASE
    keeps the cast away from any other JSON type, which would raise.
    """
    overall = ProcessedNews.sentiment["overall"]
    return case(
        (analysis_failed_sql(), None),
        (func.jsonb_typeof(overall) == "number", cast(overall.astext, Float)),
        else_=None,
    )
