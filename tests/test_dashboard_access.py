import pytest
from flask import Flask

from src.gui import access
from src.gui.access import dashboard_bind_host, protect_dashboard


@pytest.fixture
def dashboard(monkeypatch):
    monkeypatch.delenv("DASH_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("DASH_PASSWORD", raising=False)
    app = Flask(__name__)
    app.add_url_rule("/", "index", lambda: "dashboard")
    def update():
        from flask import request

        request.get_data()
        return "ok"

    app.add_url_rule("/_dash-update-component", "update", update, methods=["POST"])
    return app


def test_local_dashboard_requires_trusted_host_and_origin(dashboard):
    protect_dashboard(dashboard)
    client = dashboard.test_client()
    assert client.get("/").status_code == 200
    headers = client.get("/").headers
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "same-origin"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert client.get("/", base_url="http://untrusted.example").status_code == 400
    assert client.post("/_dash-update-component").status_code == 403
    assert client.post(
        "/_dash-update-component", headers={"Origin": "http://localhost:3000"},
    ).status_code == 403
    assert client.post(
        "/_dash-update-component", headers={"Origin": "http://localhost"},
    ).status_code == 200


def test_proxy_requires_password_and_public_origin(dashboard, monkeypatch):
    origin = "https://dashboard.example"
    password = "dashboard fixture password"
    monkeypatch.setenv("DASH_ALLOWED_ORIGINS", origin)
    monkeypatch.setenv("DASH_PASSWORD", password)
    protect_dashboard(dashboard)
    client = dashboard.test_client()
    backend = "http://dashboard.example"
    assert client.get("/", base_url=backend).status_code == 401
    assert client.get("/", base_url=backend, auth=("admin", "incorrect")).status_code == 401
    assert client.get("/", base_url=backend, auth=("admin", password)).status_code == 200
    assert client.post(
        "/_dash-update-component", base_url=backend, auth=("admin", password),
        headers={"Origin": origin},
    ).status_code == 200
    assert client.post(
        "/_dash-update-component", base_url=backend, auth=("admin", password),
        headers={"Origin": backend},
    ).status_code == 403


def test_remote_host_requires_password(dashboard, monkeypatch):
    monkeypatch.setenv("DASH_ALLOWED_ORIGINS", "https://dashboard.example")
    with pytest.raises(ValueError, match="requires DASH_PASSWORD"):
        protect_dashboard(dashboard)

    monkeypatch.setenv("DASH_HOST", "0.0.0.0")
    monkeypatch.delenv("TRADEMEUP_CONTAINER", raising=False)
    with pytest.raises(ValueError, match="requires DASH_PASSWORD"):
        dashboard_bind_host()


def test_dashboard_rejects_oversize_json_before_dispatch(dashboard, monkeypatch):
    monkeypatch.setattr(access, "MAX_DASHBOARD_REQUEST_BYTES", 32)
    protect_dashboard(dashboard)

    response = dashboard.test_client().post(
        "/_dash-update-component", headers={"Origin": "http://localhost"},
        json={"value": "a" * 40},
    )

    assert response.status_code == 413


def test_the_code_version_changes_with_the_code_only(tmp_path):
    from src.gui.utils.page_version import code_version

    (tmp_path / "a.py").write_text("1")
    (tmp_path / "notes.txt").write_text("1")
    first = code_version(tmp_path)
    (tmp_path / "notes.txt").write_text("2")
    assert code_version(tmp_path) == first
    (tmp_path / "a.py").write_text("2")
    assert code_version(tmp_path) != first


def test_page_and_responses_carry_the_same_version():
    from src.gui.app import APP_VERSION, app

    response = app.server.test_client().get("/", base_url="http://localhost:8050")
    assert f'name="app-version" content="{APP_VERSION}"' in response.text
    assert response.headers["X-App-Version"] == APP_VERSION
    assert 'integrity="sha384-' in response.text
