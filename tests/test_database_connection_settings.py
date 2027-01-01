from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import create_engine

from src.config.settings import Settings
from src.models.database import normalize_database_url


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
