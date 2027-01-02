"""Prepare the isolated backtest database for the dashboard's limited login."""
import psycopg
from psycopg import sql
from psycopg.errors import DuplicateDatabase

from scripts.backtest import SUFFIX
from src.config.settings import settings
from src.models import Base

_CORE_TABLES = frozenset({"alembic_version", "entities", "predictions", "raw_news"})


def prepare_backtest_database(database_url: str, username: str) -> bool:
    """Prepare access and return whether the backtest schema still needs initialization."""
    with psycopg.connect(database_url, autocommit=True) as admin:
        live = admin.info.dbname
        name = f"{live}{SUFFIX}"
        if live.endswith(SUFFIX) or len(name.encode()) > 63 or not username or username == admin.info.user:
            raise ValueError("The live database and dashboard role must be distinct from backtest initialization.")
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if not exists:
            try:
                admin.execute(sql.SQL("CREATE DATABASE {} OWNER {} TEMPLATE template0").format(
                    sql.Identifier(name), sql.Identifier(username),
                ))
            except DuplicateDatabase:
                # Another initializer may have created it. Verify ownership below.
                pass

    with psycopg.connect(database_url, dbname=name) as connection:
        return _prepare_database(connection, username)


def _prepare_database(connection: psycopg.Connection, username: str) -> bool:
    database = connection.info.dbname
    if not database.endswith(SUFFIX):
        raise ValueError("Backtest permissions can only be installed in the backtest database.")
    administrator = connection.info.user
    owner = connection.execute(
        "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"
    ).fetchone()[0]
    if owner not in {administrator, username}:
        raise ValueError("The backtest database is owned by an unrelated role.")
    role = sql.Identifier(username)
    name = sql.Identifier(database)
    if owner == administrator:
        if not connection.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext('backtest-data'))"
        ).fetchone()[0]:
            raise ValueError("A backtest job is running. Stop it before changing the database login.")
        tables = _legacy_tables(connection, administrator, username)
    connection.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(role))
    if owner == administrator:
        # Transfer only application relations in this database. Changing a table's
        # owner also transfers its owned sequences and indexes.
        for table in tables:
            connection.execute(sql.SQL("ALTER TABLE {} OWNER TO {}").format(
                sql.Identifier("public", table), role,
            ))
        connection.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(name, role))

    connection.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(name))
    # pgvector is installed by the administrator because it isn't a trusted
    # extension. Local test clusters may have only the standard PostgreSQL types.
    if connection.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'").fetchone():
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    return connection.execute(
        "SELECT bool_or(to_regclass('public.' || name) IS NULL) FROM unnest(%s::text[]) AS names(name)",
        (sorted(_CORE_TABLES),),
    ).fetchone()[0]


def _legacy_tables(connection: psycopg.Connection, administrator: str, username: str) -> list[str]:
    tables = connection.execute("""
        SELECT c.relname, pg_get_userbyid(c.relowner)
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
        ORDER BY c.relname
    """).fetchall()
    names = {name for name, _ in tables}
    if names and (not _CORE_TABLES <= names or not names <= set(Base.metadata.tables) | {"alembic_version"}):
        raise ValueError("The existing backtest database does not have a recognized TradeMeUp schema.")
    if any(owner not in {administrator, username} for _, owner in tables):
        raise ValueError("The existing backtest database contains tables owned by an unrelated role.")
    return [name for name, owner in tables if owner != username]


def main() -> None:
    try:
        needs_initialization = prepare_backtest_database(settings.database_url, settings.dashboard_postgres_user)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except psycopg.Error as error:
        raise SystemExit(f"Could not prepare the backtest database ({type(error).__name__}).") from None
    print("initialize" if needs_initialization else "ready")


if __name__ == "__main__":
    main()
