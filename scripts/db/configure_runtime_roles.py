"""Provision the Compose application logins after the schema is ready."""
import re

import psycopg
from psycopg import sql

from src.config.settings import settings

API_TABLES = ("data_quality_scores", "entities", "news_entity_mapping", "predictions", "processed_news", "raw_news")
WORKER_TABLES = (
    "data_quality_scores", "entities", "entity_relationships", "fact_verifications", "impact_scores",
    "market_data", "market_regimes", "news_entity_mapping", "news_fingerprints", "news_relations",
    "news_topics", "prediction_outcomes", "predictions", "processed_news", "raw_news", "signal_decay_models",
    "surprise_scores", "system_logs", "trading_simulations",
)


def configure_api_role(connection: psycopg.Connection, username: str, password: str) -> None:
    _configure_role(connection, username, password, API_TABLES, kind="API reader", write=False)


def configure_worker_role(connection: psycopg.Connection, username: str, password: str) -> None:
    _configure_role(connection, username, password, WORKER_TABLES, kind="pipeline worker", write=True)


def configure_dashboard_role(connection: psycopg.Connection, username: str, password: str) -> None:
    from src.models import Base

    tables = tuple(sorted(Base.metadata.tables))
    _configure_role(connection, username, password, tables, kind="dashboard", write=True)


def _configure_role(
    connection: psycopg.Connection, username: str, password: str, allowed_tables: tuple[str, ...], *,
    kind: str, write: bool,
) -> None:
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", username) or username.startswith("pg_"):
        raise ValueError(f"The {kind} login must be a non-reserved lowercase PostgreSQL role name.")
    if username == connection.info.user:
        raise ValueError(f"The {kind} login must differ from the database initialization role.")
    # Role creation and privilege changes are atomic, and concurrent initializers
    # for the same database serialize on the same lock.
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('trademeup:api-reader'))")
    marker = f"TradeMeUp {kind} for {connection.info.dbname}"
    existing = connection.execute("""
        SELECT shobj_description(r.oid, 'pg_authid'),
               r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls,
               EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid)
        FROM pg_roles r WHERE r.rolname = %s
    """, (username,)).fetchone()
    if existing is not None and existing != (marker, False, False):
        raise ValueError(f"The {kind} login names an existing role that this database cannot safely manage.")

    role = sql.Identifier(username)
    if existing is None:
        connection.execute(sql.SQL(
            "CREATE ROLE {} NOINHERIT NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS"
        ).format(role))
        connection.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(role, sql.Literal(marker)))

    verifier = connection.pgconn.encrypt_password(password.encode(), username.encode(), b"scram-sha-256").decode()
    connection.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(role, sql.Literal(verifier)))
    connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
        sql.Identifier(connection.info.dbname), role,
    ))
    connection.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
    connection.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(role))
    connection.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {}").format(role))
    tables = sql.SQL(", ").join(sql.Identifier("public", name) for name in allowed_tables)
    privileges = sql.SQL("SELECT, INSERT, UPDATE, DELETE" if write else "SELECT")
    connection.execute(sql.SQL("GRANT {} ON {} TO {}").format(privileges, tables, role))
    sequence_oid = None
    if write:
        sequence = connection.execute("""
            SELECT c.oid, n.nspname, c.relname
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.oid = pg_get_serial_sequence('public.system_logs', 'log_id')::regclass
        """).fetchone()
        if sequence:
            sequence_oid, schema, name = sequence
            connection.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO {}").format(
                sql.Identifier(schema, name), role,
            ))

    inherited_access = connection.execute("""
        SELECT has_database_privilege(%(role)s, current_database(), 'CREATE')
            OR EXISTS (
                SELECT 1 FROM pg_namespace n
                WHERE left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
                AND has_schema_privilege(%(role)s, n.oid, 'CREATE')
            )
            OR EXISTS (
                SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
                AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                AND has_schema_privilege(%(role)s, n.oid, 'USAGE')
                AND (
                    has_table_privilege(%(role)s, c.oid, 'TRUNCATE, REFERENCES, TRIGGER')
                    OR has_any_column_privilege(%(role)s, c.oid, 'REFERENCES')
                    OR ((NOT %(write)s OR n.nspname <> 'public' OR c.relname <> ALL(%(tables)s)) AND (
                        has_table_privilege(%(role)s, c.oid, 'DELETE')
                        OR has_any_column_privilege(%(role)s, c.oid, 'INSERT, UPDATE')
                    ))
                    OR ((n.nspname <> 'public' OR c.relname <> ALL(%(tables)s))
                        AND has_any_column_privilege(%(role)s, c.oid, 'SELECT'))
                )
            )
            OR EXISTS (
                SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
                AND c.relkind = 'S' AND has_schema_privilege(%(role)s, n.oid, 'USAGE')
                AND (
                    has_sequence_privilege(%(role)s, c.oid, 'SELECT, UPDATE')
                    OR (c.oid IS DISTINCT FROM %(sequence)s::oid AND has_sequence_privilege(%(role)s, c.oid, 'USAGE'))
                )
            )
    """, {"role": username, "tables": list(allowed_tables), "write": write, "sequence": sequence_oid}).fetchone()[0]
    if inherited_access:
        raise ValueError(f"The {kind} login has extra database privileges. Check grants to PUBLIC.")


def main() -> None:
    roles = (
        ("API", settings.api_postgres_user, settings.api_postgres_password.get_secret_value(), configure_api_role),
        ("WORKER", settings.worker_postgres_user, settings.worker_postgres_password.get_secret_value(),
         configure_worker_role),
        ("DASHBOARD", settings.dashboard_postgres_user, settings.dashboard_postgres_password.get_secret_value(),
         configure_dashboard_role),
    )
    for prefix, username, password, _ in roles:
        if bool(username) != bool(password):
            raise SystemExit(f"Set {prefix}_POSTGRES_USER and {prefix}_POSTGRES_PASSWORD together.")
    if not any(username for _, username, _, _ in roles):
        print("Using the existing database login for application services.")
        return
    try:
        with psycopg.connect(settings.database_url) as connection:
            for _, username, password, configure in roles:
                if username:
                    configure(connection, username, password)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except psycopg.Error as error:
        # A failed role command can include the password verifier in its diagnostics.
        raise SystemExit(f"Could not configure runtime database roles ({type(error).__name__}).") from None
    print("Configured runtime database roles are ready.")


if __name__ == "__main__":
    main()
