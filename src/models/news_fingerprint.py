"""Database model for the fingerprints of every article ever fetched."""
from sqlalchemy import Column, DateTime, Index, String

from src.models.database import Base, utc_now


class NewsFingerprint(Base):
    """Remembers an article version after the article itself was deleted.

    There is deliberately no foreign key to raw_news. Without this record a
    deleted article would be fetched and analyzed again while its feed lists it.
    """

    __tablename__ = "news_fingerprints"

    content_hash = Column(String(64), primary_key=True)  # content_fingerprint()
    url_hash = Column(String(64), primary_key=True)  # url_fingerprint()
    first_seen_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        Index('idx_news_fingerprints_url', 'url_hash'),
    )

    def __repr__(self):
        return f"<NewsFingerprint(content={self.content_hash[:12]}, url={self.url_hash[:12]})>"
