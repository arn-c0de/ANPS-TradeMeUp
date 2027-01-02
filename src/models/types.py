"""Custom SQLAlchemy types for PostgreSQL."""
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.types import String, TypeDecorator


class GUID(TypeDecorator):
    """PostgreSQL-native UUID type.

    Uses PostgreSQL's native UUID type for optimal performance.
    UUIDs are stored natively without string conversion overhead.
    """
    impl = UUID(as_uuid=True)
    cache_ok = True


class ClippedString(TypeDecorator):
    """VARCHAR(n) that shortens longer values instead of rejecting them.

    For text written by a language model: one overlong value made PostgreSQL
    refuse the INSERT, which rolled back the whole batch it was part of.
    """
    impl = String
    cache_ok = True

    def __init__(self, length: int):
        super().__init__(length)

    def process_bind_param(self, value, dialect):
        return None if value is None else str(value)[:self.impl.length]
