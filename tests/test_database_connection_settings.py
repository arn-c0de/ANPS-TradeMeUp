from unittest.mock import Mock

from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import create_engine

from src.config.settings import Settings
from src.models.database import normalize_database_url
from src.utils import cache, redact


def test_container_connection_handles_reserved_characters():
    settings = Settings(
        _env_file=None,
        POSTGRES_HOST="postgres",
        POSTGRES_USER="fixture@user",
        POSTGRES_PASSWORD="space & # / % ? : @",
        POSTGRES_DB="fixture/name",
    )
    expected = {
        "host": "postgres",
        "user": "fixture@user",
        "password": "space & # / % ? : @",
        "dbname": "fixture/name",
    }

    assert conninfo_to_dict(settings.database_url) == expected

    engine = create_engine(normalize_database_url(settings.database_url))
    _, kwargs = engine.dialect.create_connect_args(engine.url)
    assert {key: kwargs[key] for key in expected} == expected
    assert expected["password"] not in repr(settings)


def test_explicit_local_database_url_still_works():
    url = "postgresql://test@localhost/test"
    settings = Settings(_env_file=None, POSTGRES_HOST="", DATABASE_URL=url)

    assert settings.database_url == url


def test_shared_cache_uses_the_configured_password_without_logging_it(monkeypatch, caplog):
    password = "fixture-cache@password"
    settings = Settings(_env_file=None, REDIS_PASSWORD=password)
    factory = Mock()
    monkeypatch.setattr("src.config.settings.settings", settings)
    monkeypatch.setattr(redact, "settings", settings)
    monkeypatch.setattr(cache.redis.Redis, "from_url", factory)

    cache.DatabaseCache()

    assert factory.call_args.kwargs["password"] == password
    assert password not in repr(settings)
    assert redact.redact_text(password) == "[REDACTED]"
    factory.return_value.ping.side_effect = cache.redis.exceptions.AuthenticationError(f"rejected: {password}")
    assert not cache.DatabaseCache().enabled
    assert "rejected: [REDACTED]" in caplog.text
    assert password not in caplog.text
