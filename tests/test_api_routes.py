from base64 import b64encode
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import Mock
from urllib.parse import quote
from uuid import uuid4

import psycopg
import pytest
from bs4 import BeautifulSoup
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.errors import QueryCanceled
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from scripts.db.configure_runtime_roles import (
    API_TABLES,
    configure_api_role,
    configure_dashboard_role,
    configure_worker_role,
)
from src.api import database
from src.api.database import get_api_db
from src.api.docs import _secure_docs
from src.api.main import app
from src.config.settings import settings
from src.models.data_quality import DataQualityScore
from src.models.database import SessionLocal
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews


@pytest.fixture
def client(monkeypatch):
    with SessionLocal() as db:
        monkeypatch.setitem(app.dependency_overrides, get_api_db, lambda: db)
        with TestClient(app, base_url="http://localhost") as test_client:
            yield test_client, db


@pytest.mark.parametrize(("path", "params"), [
    ("/entities/", {"entity_type": "x" * 21}),
    ("/entities/too\x00short", {}),
    ("/news/", {"source": "a\x00b"}),
    ("/news/", {"event_type": "x" * 51}),
    ("/predictions/", {"entity_id": "x" * 51}),
    ("/predictions/", {"horizon": "a\x00b"}),
    ("/news/", {"start_date": "2026-03-02", "end_date": "2026-03-01"}),
    ("/predictions/", {"start_date": "2026-02-29", "end_date": "2026-03-01"}),
])
def test_invalid_filters_are_rejected_before_querying(monkeypatch, path, params):
    monkeypatch.setitem(app.dependency_overrides, get_api_db, object)
    test_client = TestClient(app, base_url="http://localhost")
    response = test_client.get(settings.api_v1_prefix + quote(path), params=params)
    assert response.status_code == 422


def test_api_health_sends_security_headers():
    response = TestClient(app, base_url="http://localhost").get("/health")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("available", [True, False])
def test_api_readiness_checks_database_access(monkeypatch, available):
    database_session = Mock()
    if not available:
        database_session.execute.side_effect = OperationalError("private query", {}, RuntimeError("private error"))
    monkeypatch.setitem(app.dependency_overrides, get_api_db, lambda: database_session)

    response = TestClient(app, base_url="http://localhost").get("/ready")

    assert response.status_code == (200 if available else 503)
    assert response.json() == {"status": "ready" if available else "unavailable"}
    assert response.headers["Cache-Control"] == "no-store"
    database_session.execute.assert_called_once()


@pytest.mark.parametrize(("path", "assets"), [("/docs", 2), ("/redoc", 1)])
def test_api_documentation_checks_cdn_asset_integrity(path, assets):
    client = TestClient(app, base_url="http://localhost", root_path="/trade")
    response = client.get(path)
    assert response.status_code == 200
    assert "/trade/openapi.json" in response.text
    assert response.text.count('integrity="sha384-') == assets
    assert response.text.count('crossorigin="anonymous"') == assets


@pytest.mark.parametrize(("path", "inline_count"), [("/docs", 1), ("/redoc", 0), ("/docs/oauth2-redirect", 1)])
def test_api_documentation_restricts_script_sources(path, inline_count):
    response = TestClient(app, base_url="http://localhost", root_path="/trade").get(path)
    assert response.status_code == 200
    directives = dict(item.strip().split(" ", 1) for item in response.headers["Content-Security-Policy"].split(";"))
    sources = directives["script-src-elem"].split()
    scripts = BeautifulSoup(response.text, "html.parser").find_all("script")
    inline = [str(script.string or "") for script in scripts if not script.has_attr("src")]
    assert len(inline) == inline_count
    hashes = [f"'sha256-{b64encode(sha256(script.encode()).digest()).decode()}'" for script in inline]
    external = [script for script in scripts if script.has_attr("src")]
    assert len(external) == (0 if path.endswith("oauth2-redirect") else 1)
    assert all(script.get("integrity", "").startswith("sha384-") for script in external)
    assert set(sources) == {script["src"] for script in external}.union(hashes)
    assert directives["script-src-attr"] == "'none'"
    assert directives["base-uri"] == "'none'"


def test_docs_csp_hashes_script_source_with_browser_line_endings():
    script = '\n  console.log("&amp;");\n'
    page = HTMLResponse(
        "<!-- <script>commented out</script> -->"
        + "<script>" + script.replace("\n", "\r\n") + "</script>"
    )

    response = _secure_docs(page)

    digest = b64encode(sha256(script.encode()).digest()).decode()
    assert f"script-src-elem 'sha256-{digest}';" in response.headers["Content-Security-Policy"]


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
def test_api_documentation_encodes_mount_path_in_local_urls(path):
    root_path = """//trade's "view"<EU>/already%20encoded/"""
    response = TestClient(app, base_url="http://localhost", root_path=root_path).get(path)
    assert response.status_code == 200
    prefix = "/trade%27s%20%22view%22%3CEU%3E/already%20encoded"
    assert f"{prefix}/openapi.json" in response.text
    if path == "/docs":
        assert f"{prefix}/docs/oauth2-redirect" in response.text
    assert root_path not in response.text


@pytest.mark.requires_database
def test_dedicated_api_role_can_only_read_its_allowlist():
    username = f"trademeup_api_test_{uuid4().hex[:12]}"
    with psycopg.connect(settings.database_url) as connection:
        try:
            configure_api_role(connection, username, "test-fixture-password")
            configure_api_role(connection, username, "test-fixture-password")
            for table in API_TABLES:
                assert connection.execute(
                    "SELECT has_table_privilege(%s, %s, 'SELECT')", (username, f"public.{table}"),
                ).fetchone() == (True,)
            for table, permission in [
                ("raw_news", "INSERT"), ("predictions", "UPDATE"), ("system_logs", "INSERT"),
                ("portfolio_transactions", "SELECT"), ("portfolio_cash", "SELECT"),
            ]:
                assert connection.execute(
                    "SELECT has_table_privilege(%s, %s, %s)", (username, f"public.{table}", permission),
                ).fetchone() == (False,)
        finally:
            connection.rollback()


@pytest.mark.requires_database
def test_api_role_setup_refuses_to_change_an_unrelated_role():
    username = f"trademeup_existing_test_{uuid4().hex[:12]}"
    with psycopg.connect(settings.database_url) as connection:
        try:
            connection.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(username)))
            with pytest.raises(ValueError, match="existing role"):
                configure_api_role(connection, username, "test-fixture-password")
        finally:
            connection.rollback()


@pytest.mark.requires_database
def test_pipeline_role_can_write_its_data_without_access_to_the_portfolio():
    username = f"trademeup_worker_test_{uuid4().hex[:12]}"
    with psycopg.connect(settings.database_url) as connection:
        try:
            configure_worker_role(connection, username, "test-fixture-password")
            for table, permission, allowed in [
                ("raw_news", "INSERT", True), ("predictions", "UPDATE", True), ("system_logs", "DELETE", True),
                ("portfolio_transactions", "SELECT", False), ("portfolio_assets", "UPDATE", False),
                ("chart_overlays", "SELECT", False), ("predictions", "TRUNCATE", False),
            ]:
                assert connection.execute(
                    "SELECT has_table_privilege(%s, %s, %s)", (username, f"public.{table}", permission),
                ).fetchone() == (allowed,)
            assert connection.execute(
                "SELECT has_sequence_privilege(%s, pg_get_serial_sequence('public.system_logs', 'log_id'), 'USAGE')",
                (username,),
            ).fetchone() == (True,)
        finally:
            connection.rollback()


@pytest.mark.requires_database
def test_dashboard_role_can_manage_trades_without_database_or_schema_administration():
    username = f"trademeup_dashboard_test_{uuid4().hex[:12]}"
    with psycopg.connect(settings.database_url) as connection:
        try:
            configure_dashboard_role(connection, username, "test-fixture-password")
            assert connection.execute("""
                SELECT has_table_privilege(%s, 'public.portfolio_transactions', 'INSERT'),
                       has_table_privilege(%s, 'public.chart_overlays', 'UPDATE'),
                       has_schema_privilege(%s, 'public', 'CREATE'),
                       has_database_privilege(%s, current_database(), 'CREATE'),
                       (SELECT rolcreatedb OR rolcreaterole OR rolsuper FROM pg_roles WHERE rolname = %s)
            """, (username,) * 5).fetchone() == (True, True, False, False, False)
        finally:
            connection.rollback()


@pytest.mark.requires_database
def test_api_starts_read_only_transactions_and_does_not_change_other_sessions():
    with SessionLocal() as db:
        timeout = db.scalar(text("SHOW statement_timeout"))
    for db in get_api_db():
        assert db.scalar(text("SHOW transaction_read_only")) == "on"
        effective = db.scalar(text("SELECT setting::integer FROM pg_settings WHERE name = 'statement_timeout'"))
        assert 0 < effective <= database._STATEMENT_TIMEOUT_MS
    with SessionLocal() as db:
        assert db.scalar(text("SHOW transaction_read_only")) == "off"
        assert db.scalar(text("SHOW statement_timeout")) == timeout


@pytest.mark.requires_database
def test_api_queries_are_canceled_at_the_time_limit(monkeypatch):
    monkeypatch.setattr(database, "_STATEMENT_TIMEOUT_MS", 20)
    for db in get_api_db():
        with pytest.raises(OperationalError) as error:
            db.execute(text("SELECT pg_sleep(0.5)"))
        assert isinstance(error.value.orig, QueryCanceled)


def test_api_returns_a_sanitized_response_when_a_query_is_canceled(monkeypatch):
    def canceled_query():
        raise OperationalError("private SQL", {}, QueryCanceled("private database message"))

    monkeypatch.setitem(app.dependency_overrides, get_api_db, canceled_query)
    client = TestClient(app, base_url="http://localhost")
    response = client.get(settings.api_v1_prefix + "/entities/")
    assert response.status_code == 503
    assert "private" not in response.text
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.requires_database
def test_news_list_escapes_source_and_distinguishes_midnight_from_a_date(client):
    test_client, db = client
    tag = uuid4().hex
    midnight = datetime(2026, 3, 1, tzinfo=UTC)
    rows = [
        RawNews(
            source=tag + source, title=title, full_text="Article body",
            url=f"https://example.test/{tag}/{title}", published_at=timestamp,
        )
        for source, title, timestamp in [
            ("_%", "early", midnight - timedelta(hours=1)),
            ("_%", "late", midnight + timedelta(hours=12)),
            ("ab", "unmatched", midnight - timedelta(hours=1)),
        ]
    ]
    db.add_all(rows)
    db.flush()
    db.add(DataQualityScore(news_id=rows[0].news_id, quality_score=0.9, validation_flags={}))
    db.add(ProcessedNews(news_id=rows[0].news_id, event_type="earnings", sentiment={"overall": 0.1}))
    db.flush()

    url = settings.api_v1_prefix + "/news/"
    params = {"source": tag + "_%", "min_quality": 0}
    response = test_client.get(url, params={**params, "end_date": "2026-03-01"})
    assert response.status_code == 200
    late, early = response.json()
    assert late["title"] == "late" and late["sentiment"] is None
    assert early["title"] == "early"
    assert early["quality_score"] == 0.9
    assert early["event_type"] == "earnings"

    response = test_client.get(url, params={**params, "end_date": "2026-03-01T00:00:00Z"})
    assert response.json() == [early]
    response = test_client.get(url, params={**params, "end_date": "2026-03-01T00:00:00+02:00"})
    assert response.json() == []


@pytest.mark.requires_database
def test_prediction_list_and_summary_handle_existing_data(client):
    test_client, db = client
    tag = uuid4().hex
    entity = Entity(entity_id=tag, entity_type="company", entity_name="Test company")
    db.add(entity)
    db.flush()
    url = settings.api_v1_prefix + "/predictions/"
    baseline = test_client.get(url + "statistics/summary").json()

    timestamp = datetime(2026, 3, 1, tzinfo=UTC)
    db.add_all([
        Prediction(entity_id=tag, timestamp=timestamp, created_at=timestamp, horizon="1d",
                   direction_probabilities={"up": 10**400}, expected_return={"mean": 0.01},
                   confidence=float("nan"), model_version="test"),
        Prediction(entity_id=tag, timestamp=timestamp, created_at=timestamp + timedelta(hours=1), horizon="1d",
                   direction_probabilities='{"down": 1.0}', expected_return='{"mean": -0.02}',
                   confidence=0.75, model_version="test"),
    ])
    db.flush()
    params = {"entity_id": tag, "start_date": "2026-03-01T01:00:00Z"}
    response = test_client.get(url, params=params)
    assert response.status_code == 200
    prediction, = response.json()
    assert prediction["entity_name"] == entity.entity_name
    assert prediction["direction_probabilities"] == {"down": 1.0}
    assert prediction["expected_return"] == {"mean": -0.02}

    response = test_client.get(url + "statistics/summary")
    assert response.status_code == 200
    summary = response.json()
    assert summary["total_predictions"] == baseline["total_predictions"] + 2
    assert summary["bullish_predictions"] == baseline["bullish_predictions"] + 1
    assert summary["bearish_predictions"] == baseline["bearish_predictions"] + 1
    assert 0.0 <= summary["average_confidence"] <= 1.0
