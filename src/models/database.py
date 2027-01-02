"""Database connection and session management."""
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from src.config.settings import settings


def utc_now():
    """
    Return timezone-aware UTC datetime for PostgreSQL compatibility.

    Use this instead of datetime.utcnow() which returns naive datetime.
    PostgreSQL DateTime(timezone=True) columns require timezone-aware datetimes.
    """
    return datetime.now(UTC)


def normalize_database_url(database_url: str) -> str:
    """Normalize PostgreSQL URLs to the psycopg3 SQLAlchemy driver."""
    if database_url.startswith("postgresql://"):
        return database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    return database_url


database_url = normalize_database_url(settings.database_url)

# Seconds to wait for a connection. The driver waits 130, and an error that is logged
# meanwhile blocks its thread for as long, see DBLogHandler.
CONNECT_TIMEOUT_SECONDS = 10

# Create SQLAlchemy engine with larger pool for concurrent GUI callbacks
engine = create_engine(
    database_url,
    connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    pool_pre_ping=True,
    pool_size=20,  # Increased from 10 to handle concurrent Dash callbacks
    max_overflow=30,  # Increased from 20
    pool_timeout=30,  # Add timeout to prevent indefinite waiting
    pool_recycle=3600,  # Recycle connections after 1 hour
    hide_parameters=True,  # SQL parameters can contain private article and account data
    echo=settings.log_level == "DEBUG"
)

# Session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

class Base(DeclarativeBase):
    """Base class for all models."""


def get_db() -> Generator[Session, None, None]:
    """
    Dependency function to get database session.
    Yields a database session and closes it after use.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def get_scoped_session() -> Iterator[Session]:
    """
    Context manager for scoped database sessions with automatic transaction management.

    Usage:
        with get_scoped_session() as db:
            # Do database operations
            db.add(record)
            # Commit happens automatically on success

    On exception, automatically rolls back transaction.
    Always closes session on exit.
    """
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
