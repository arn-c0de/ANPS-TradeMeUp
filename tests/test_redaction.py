import logging
import sys
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete

from src.config.settings import settings
from src.gui.tabs import system, testing
from src.models import database
from src.models.system_logs import SystemLog
from src.utils.activity_logger import ActivityLogger
from src.utils.db_log_handler import DBLogHandler
from src.utils.redact import redact_log_details, redact_text, redact_url, set_status
from src.utils.script_logging import RedactingFormatter


def test_redact_url_with_full_url():
    url = "postgresql://user:pass@db.example.com:5432/db"
    assert redact_url(url) == "postgresql://db.example.com"


def test_redact_url_empty_or_none():
    assert redact_url("") == "NOT SET"
    assert redact_url(None) == "NOT SET"


def test_set_status():
    assert set_status("abc") == "SET"
    assert set_status("") == "NOT SET"
    assert set_status(None) == "NOT SET"


def test_redaction_covers_url_authentication_and_encoded_configured_keys(monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "key with/slash")
    message = redact_text(
        "Connect postgresql://sample:secret-password@db.example/db?apiKey=secret-param; "
        "Authorization: Bearer secret-bearer\n"
        "Cookie: session=secret-cookie; other=other-cookie\n"
        "Provider key key+with%2Fslash"
    )
    for secret in ("secret-password", "secret-param", "secret-bearer", "secret-cookie", "other-cookie", "key+with%2Fslash"):
        assert secret not in message
    assert "db.example" in message


def test_redaction_covers_unknown_tokens_and_encoded_query_keys():
    message = redact_text(
        "https://provider.example/items?%74oken=synthetic-ticket&api%5Fkey=synthetic-key&%70age=2 "
        "idToken=synthetic-identity reset_token=synthetic-reset "
        "Authorization: Token synthetic-auth"
    )
    assert message == (
        "https://provider.example/items?%74oken=[REDACTED]&api%5Fkey=[REDACTED]&%70age=2 "
        "idToken=[REDACTED] reset_token=[REDACTED] Authorization: [REDACTED]"
    )
    assert redact_log_details({"idToken": "synthetic-identity", "page": 2}) == {"idToken": "[REDACTED]", "page": 2}


def test_access_formatters_keep_request_path_and_status_without_query_values():
    from uvicorn.logging import AccessFormatter

    formatter = RedactingFormatter(AccessFormatter("%(request_line)s %(status_code)s", use_colors=False))
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1234", "GET", "/api/v1/news?search=synthetic-private-filter", "1.1", 200), None,
    )
    assert formatter.format(record) == "GET /api/v1/news HTTP/1.1 200 OK"
    assert record.args[2].endswith("synthetic-private-filter")

    record = logging.LogRecord(
        "werkzeug", logging.INFO, __file__, 1, '"%s" %s %s',
        ("\x1b[33mGET /assets/theme.css?v=123 HTTP/1.1\x1b[0m", 404, "-"), None,
    )
    assert RedactingFormatter().format(record) == '"\x1b[33mGET /assets/theme.css HTTP/1.1\x1b[0m" 404 -'


def test_console_and_database_retry_keep_errors_redacted(monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "fixture-provider-token")
    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    session.commit.side_effect = [OSError("database offline"), None]
    monkeypatch.setattr(database, "SessionLocal", lambda: session)
    handler = DBLogHandler()
    try:
        try:
            raise RuntimeError("Authorization: Bearer fixture-provider-token")
        except RuntimeError as error:
            first = logging.LogRecord("fixture", logging.ERROR, __file__, 1, str(error), (), sys.exc_info())
        assert "fixture-provider-token" not in RedactingFormatter().format(first)
        handler.emit(first)
        handler.emit(logging.LogRecord("fixture", logging.ERROR, __file__, 1, "second", (), None))

        stored = session.add_all.call_args.args[0]
        assert len(stored) == 2 and stored[1].message == "second"
        assert "fixture-provider-token" not in stored[0].message
        assert "fixture-provider-token" not in stored[0].details["exception"]
    finally:
        handler.close()


def test_activity_logger_masks_details_and_keeps_each_file_event_on_one_line(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "news_api_key", "fixture-news-token")
    activity = ActivityLogger(str(tmp_path))
    save = Mock()
    monkeypatch.setattr(activity, "_write_to_db", save)

    activity.log_activity(
        "Upstream failure\napiKey=fixture-news-token",
        details={"request": {"Authorization": "Bearer unrelated-value"}},
    )

    for path in (activity.activity_log, activity.dashboard_log):
        text = path.read_text()
        assert len(text.splitlines()) == 1
        assert "\\n" in text
        assert "fixture-news-token" not in text
    assert save.call_args.args[-1] == {"request": {"Authorization": "[REDACTED]"}}


def test_dashboard_activity_redacts_old_lines_in_text_and_tooltip(tmp_path, monkeypatch):
    from src.gui.tabs.dashboard.data import get_live_agent_activity

    monkeypatch.chdir(tmp_path)
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "pipeline_activity.log").write_text(
        "[2027-01-02 02:15:53] ERROR: Provider rejected token=synthetic-old-token\n", encoding="utf-8"
    )

    message = get_live_agent_activity().children[0].children[-1]
    assert message.children == "Provider rejected token=[REDACTED]"
    assert message.title == "[2027-01-02 02:15:53] ERROR: Provider rejected token=[REDACTED]"


def test_dashboard_agent_diagnostic_redacts_error_and_traceback(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "fixture-provider-failure")
    monkeypatch.setattr(testing, "build_agent", Mock(side_effect=RuntimeError("fixture-provider-failure")))

    success, message, details = testing.test_agent("agent_1")

    assert not success
    assert "fixture-provider-failure" not in message
    assert "fixture-provider-failure" not in details["traceback"]


@pytest.mark.requires_database
def test_log_query_redacts_historical_entries_and_treats_search_as_literal(monkeypatch):
    source = f"test-{uuid4().hex}"
    monkeypatch.setattr(settings, "openai_api_key", "fixture-historical-secret")

    try:
        with database.SessionLocal.begin() as db:
            db.add_all([
                SystemLog(source=source, message="Batch 100% complete", details={"api_key": "old-token"}),
                SystemLog(source=source, message="Provider rejected fixture-historical-secret"),
            ])

        assert [row["message"] for row in system._query_logs(source, "all", 100, "%")] == ["Batch 100% complete"]
        rows = system._query_logs(source, "all", 1000000, "")
        assert {row["message"] for row in rows} == {
            "Batch 100% complete", "Provider rejected [REDACTED]",
        }
        assert any(row["details"] == {"api_key": "[REDACTED]"} for row in rows)
    finally:
        with database.SessionLocal.begin() as db:
            db.execute(delete(SystemLog).where(SystemLog.source == source))
