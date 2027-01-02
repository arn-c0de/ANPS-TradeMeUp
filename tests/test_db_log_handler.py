"""Which log records reach the system_logs table."""
import logging

import pytest

from src.utils.db_log_handler import DBLogHandler


@pytest.mark.parametrize("name, level, stored", [
    ("werkzeug", logging.INFO, False),
    ("werkzeug", logging.WARNING, True),
    ("src.gui.app", logging.INFO, True),
])
def test_requests_of_the_dashboard_are_not_stored(monkeypatch, name, level, stored):
    handler = DBLogHandler()
    monkeypatch.setattr(handler, "_write_loop", lambda: None)
    handler.emit(logging.LogRecord(name, level, __file__, 1, "GET /", None, None))
    assert bool(handler._buffer) is stored
    handler._buffer.clear()
