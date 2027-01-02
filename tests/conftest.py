"""Shared pytest configuration.

A handful of tests exercise the real database rather than a fake. Without a
running PostgreSQL they used to fail with a SQLAlchemy connection error, which
reads as "the code is broken" when it only means "no database here" - and it
left a clean checkout with a red suite. They are marked instead, and skipped
when the database genuinely cannot be reached.
"""
import logging
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

# Tests run run.sh, which must never touch the data shared with other computers
os.environ["TRADEMEUP_SYNC_DIR"] = "/nonexistent/trademeup-sync"

DATABASE_MARKER = "requires_database"

# Probed once per session: a connection attempt per test would be slow, and
# the answer cannot change mid-run in any way we care about.
_database_available: bool | None = None


def _probe_database() -> bool:
    """Whether the configured database accepts a connection."""
    try:
        from sqlalchemy import text

        from src.models.database import engine

        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True, scope="session")
def _private_activity_log(tmp_path_factory):
    """Keep test runs out of the activity log of the real pipeline."""
    from src.utils.activity_logger import activity_logger

    log_dir = tmp_path_factory.mktemp("logs")
    activity_logger.activity_log = log_dir / "pipeline_activity.log"
    activity_logger.dashboard_log = log_dir / "dashboard.log"
    activity_logger._write_to_db = lambda *_: None


@pytest.fixture(autouse=True, scope="session")
def _no_query_cache():
    """Tests write rows and read them back at once, and must not see results of the running stack."""
    from src.utils import cache

    cache._db_cache = cache.DatabaseCache(enabled=False)


def database_available() -> bool:
    global _database_available

    if _database_available is None:
        _database_available = _probe_database()

    return _database_available


def _keep_logs_out_of_the_database():
    """Importing the dashboard or the pipeline attaches a handler that writes to ``system_logs``.

    It would stay on the root logger for all later tests and store their messages
    in the configured database. Done before the test modules are imported.
    """
    from src.utils import db_log_handler

    db_log_handler.attach_db_handler = lambda *_args, **_kwargs: logging.NullHandler()


def pytest_configure(config):
    _keep_logs_out_of_the_database()
    config.addinivalue_line(
        "markers",
        f"{DATABASE_MARKER}: test needs a reachable PostgreSQL instance",
    )


def pytest_collection_modifyitems(config, items):
    if database_available():
        return

    skip = pytest.mark.skip(
        reason="no reachable database (start it with `docker compose up -d postgres`)"
    )
    for item in items:
        if DATABASE_MARKER in item.keywords:
            item.add_marker(skip)
