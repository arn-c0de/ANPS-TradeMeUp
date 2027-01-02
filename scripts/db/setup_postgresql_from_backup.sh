#!/bin/bash
# ============================================================================
# TradeMeUp - PostgreSQL Setup with Backup Import
# ============================================================================
# This script:
# 1. Checks PostgreSQL installation
# 2. Creates database and user
# 3. Imports backup from external drive
# 4. Sets up environment configuration
# ============================================================================

set -e
umask 077

CALLER_DIR="$PWD"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

DB_NAME="trademeup"
DB_USER="trademeup_user"
DB_HOST="${PGHOST:-localhost}"
DB_PORT="${PGPORT:-5432}"
# This operation takes its endpoint from PGHOST and PGPORT. In particular,
# libpq's hostaddr would otherwise override where an explicit host connects.
unset PGHOSTADDR PGSERVICE

allow_plain_sql=false
if [ "${1:-}" = "--allow-plain-sql" ]; then
    allow_plain_sql=true
    shift
fi
if [ "${1:-}" = "--" ]; then
    shift
fi
BACKUP_FILE="${1:-${TRADEMEUP_BACKUP_FILE:-}}"

if [ -z "$BACKUP_FILE" ] || [ "$#" -gt 1 ]; then
    cat <<USAGE
Usage: $(basename "$0") [--allow-plain-sql] <backup-file>
   or: TRADEMEUP_BACKUP_FILE=<backup-file> $(basename "$0")

Restores into a staging database and switches it to '$DB_NAME' after verification.
Use a trusted pg_dump archive. Legacy plain SQL files require --allow-plain-sql.
USAGE
    exit 2
fi
case "$BACKUP_FILE" in
    /*) ;;
    *) BACKUP_FILE="$CALLER_DIR/$BACKUP_FILE" ;;
esac

echo "================================================================================"
echo "🚀 TradeMeUp - PostgreSQL Setup with Backup Import"
echo "================================================================================"
echo ""
echo "Backup file: $BACKUP_FILE"
echo "Target database: $DB_NAME"
echo ""

# Check if backup file exists
if [ ! -f "$BACKUP_FILE" ]; then
    echo "❌ ERROR: Backup file not found!"
    echo "   Given: $BACKUP_FILE"
    echo ""
    echo "   Pass the dump as an argument, or set TRADEMEUP_BACKUP_FILE."
    echo ""
    exit 1
fi
if pg_restore --list -- "$BACKUP_FILE" >/dev/null 2>&1; then
    archive=true
elif [ "$allow_plain_sql" = true ]; then
    archive=false
else
    echo "Use a readable PostgreSQL archive from pg_dump -Fc. For trusted legacy SQL, pass --allow-plain-sql." >&2
    exit 2
fi

if [[ ! "$DB_PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$DB_PORT < 1 || 10#$DB_PORT > 65535 )); then
    echo "PGPORT must be a PostgreSQL port number." >&2
    exit 2
fi
DB_PORT=$((10#$DB_PORT))
case "$DB_HOST" in
    *,* | *$'\r'* | *$'\n'*)
        echo "PGHOST must name one PostgreSQL server." >&2
        exit 2
        ;;
esac

BACKUP_SIZE=$(du -h -- "$BACKUP_FILE" | cut -f1)
echo "✅ Backup file found (Size: $BACKUP_SIZE)"
echo ""

# Check PostgreSQL installation
echo "🔍 Checking PostgreSQL installation..."
if ! command -v psql &> /dev/null; then
    echo "❌ PostgreSQL client (psql) not found!"
    echo ""
    echo "Install PostgreSQL:"
    echo "  Ubuntu/Debian: sudo apt install postgresql postgresql-contrib"
    echo "  Fedora/RHEL:   sudo dnf install postgresql postgresql-server"
    echo "  Arch:          sudo pacman -S postgresql"
    echo ""
    read -p "Press enter to exit..."
    exit 1
fi
echo "✅ PostgreSQL client found"
echo ""

# Check if PostgreSQL server is running
echo "🔍 Checking PostgreSQL server..."
if ! pg_isready -h "$DB_HOST" -p "$DB_PORT" &> /dev/null; then
    echo "⚠️  PostgreSQL server not running!"
    echo ""
    echo "Start PostgreSQL:"
    echo "  Ubuntu/Debian: sudo systemctl start postgresql"
    echo "  Docker:        docker-compose up -d"
    echo ""
    read -p "Start with Docker Compose? (y/n): " start_docker
    if [ "$start_docker" = "y" ] || [ "$start_docker" = "Y" ]; then
        if [ -f "docker-compose.yml" ]; then
            docker-compose up -d postgres
            sleep 3
            if ! pg_isready -h "$DB_HOST" -p "$DB_PORT" &> /dev/null; then
                echo "❌ Failed to start PostgreSQL"
                exit 1
            fi
            echo "✅ PostgreSQL started via Docker"
        else
            echo "❌ docker-compose.yml not found"
            exit 1
        fi
    else
        exit 1
    fi
else
    echo "✅ PostgreSQL server is running"
fi
echo ""

# Create database and user
echo "📦 Setting up database and user..."
echo ""

# Check if we need sudo for postgres user
PSQL_CMD=(psql -X -v ON_ERROR_STOP=1 -p "$DB_PORT" -d postgres)
if [ -z "${PGHOST:-}" ] && command -v sudo &> /dev/null && [ -d "/var/run/postgresql" ]; then
    PSQL_CMD=(sudo -u postgres "${PSQL_CMD[@]}" -h /var/run/postgresql)
elif [ -n "${PGHOST:-}" ]; then
    PSQL_CMD+=(-h "$DB_HOST")
fi

restore_id=$(openssl rand -hex 8)
restore_tmp=$(mktemp -d)
staging_created=false
role_created=false
staging_db="${DB_NAME}_restore_${restore_id}"
previous_db="${DB_NAME}_previous_${restore_id}"

cleanup_restore() {
    if [ "$staging_created" = true ]; then
        "${PSQL_CMD[@]}" -q -c "DROP DATABASE IF EXISTS $staging_db;" || true
    fi
    if [ "$role_created" = true ]; then
        "${PSQL_CMD[@]}" -q -c "DROP ROLE IF EXISTS $DB_USER;" || true
    fi
    rm -f -- "$restore_tmp/pgpass" "$restore_tmp/archive-list" "$restore_tmp/restore-list"
    rmdir -- "$restore_tmp"
}
trap cleanup_restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

original_oid=$("${PSQL_CMD[@]}" -Atc "SELECT oid FROM pg_database WHERE datname = '$DB_NAME'")
if [ -n "$original_oid" ]; then
    echo "Database '$DB_NAME' exists and will be kept as '$previous_db' if the restore succeeds."
    read -rp "Switch over after verifying the backup? (y/n): " confirm_restore
    if [[ "$confirm_restore" != [yY] ]]; then
        exit 1
    fi
fi

# Reuse credentials for an existing role. Generate a password for a new role.
if [ "$("${PSQL_CMD[@]}" -Atc "SELECT 1 FROM pg_roles WHERE rolname = '$DB_USER'")" = "1" ]; then
    DB_PASS="${TRADEMEUP_DB_PASSWORD:-}"
    if [ -z "$DB_PASS" ] && [ -f .env.local ]; then
        DB_PASS=$(python3 -c '
from pathlib import Path
from urllib.parse import unquote, urlsplit

for line in reversed(Path(".env.local").read_text(encoding="utf-8").splitlines()):
    if line.startswith("DATABASE_URL="):
        url = urlsplit(line.partition("=")[2].strip().strip(chr(34)).strip(chr(39)))
        if url.username == "trademeup_user" and url.hostname == "localhost":
            print(unquote(url.password or ""), end="")
        break
')
    fi
    if [ -z "$DB_PASS" ] && [ -t 0 ]; then
        read -rsp "PostgreSQL password for $DB_USER: " DB_PASS
        echo ""
    fi
    if [ -z "$DB_PASS" ] || [[ "$DB_PASS" == *$'\n'* || "$DB_PASS" == *$'\r'* ]]; then
        echo "Provide the existing role password through TRADEMEUP_DB_PASSWORD or at the prompt."
        exit 1
    fi
else
    echo "Creating user '$DB_USER'..."
    DB_PASS="$(openssl rand -hex 32)"
    printf "CREATE USER %s WITH PASSWORD '%s';\n" "$DB_USER" "$DB_PASS" | "${PSQL_CMD[@]}" -q
    role_created=true
fi
unset TRADEMEUP_DB_PASSWORD
escaped_pass=${DB_PASS//\\/\\\\}
escaped_pass=${escaped_pass//:/\\:}
escaped_host=${DB_HOST//\\/\\\\}
escaped_host=${escaped_host//:/\\:}
printf '%s:%s:%s:%s:%s\n' "$escaped_host" "$DB_PORT" "$staging_db" "$DB_USER" "$escaped_pass" > "$restore_tmp/pgpass"
staging_env=(env -u PGPASSWORD "PGPASSFILE=$restore_tmp/pgpass")

# Keep staging inaccessible until its database ACL is in place.
"${PSQL_CMD[@]}" -c "CREATE DATABASE $staging_db OWNER $DB_USER TEMPLATE template0 ALLOW_CONNECTIONS false;"
staging_created=true
"${PSQL_CMD[@]}" -c "
    BEGIN;
    REVOKE ALL ON DATABASE $staging_db FROM PUBLIC;
    ALTER DATABASE $staging_db ALLOW_CONNECTIONS true;
    COMMIT;"

# Import backup
echo "📥 Importing backup (this may take a few minutes)..."
echo ""

# Keep archive input out of the psql script interpreter.
if [ "$archive" = true ]; then
    options=()
    pg_restore --list -- "$BACKUP_FILE" >"$restore_tmp/archive-list"
    vector_entry='^[0-9]+; [0-9]+ [0-9]+ EXTENSION - vector[[:space:]]*$'
    if grep -Eq "$vector_entry" "$restore_tmp/archive-list"; then
        # pgvector requires an administrator to install it. Restore the rest as the app role.
        "${PSQL_CMD[@]}" -d "$staging_db" -c 'CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;'
        vector_comment='^[0-9]+; [0-9]+ [0-9]+ COMMENT - EXTENSION vector[[:space:]]*$'
        sed -E "/$vector_entry/d; /$vector_comment/d" "$restore_tmp/archive-list" >"$restore_tmp/restore-list"
        options+=(--use-list "$restore_tmp/restore-list")
    fi
    restore=(pg_restore --no-password --single-transaction --no-owner --no-privileges "${options[@]}"
        -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$staging_db" -- "$BACKUP_FILE")
else
    echo "Using psql for plain SQL dump..."
    restore=(psql -X -w -v ON_ERROR_STOP=1 --single-transaction
        -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$staging_db" -f "$BACKUP_FILE")
fi

# A PostgreSQL restore error can include data from the row that failed.
if "${staging_env[@]}" "${restore[@]}" >/dev/null 2>&1; then
    echo "✅ Backup imported successfully"
else
    RESTORE_EXIT=$?
    echo "Restore failed with exit code $RESTORE_EXIT. The current database was not replaced." >&2
    exit "$RESTORE_EXIT"
fi
echo ""

# Verify data
echo "🔍 Verifying import..."
check_sql="
    SELECT (SELECT oid FROM pg_database WHERE datname = current_database()),
           count(*) FILTER (WHERE c.relname IN ('raw_news', 'entities', 'predictions')), count(*)
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p');
"
table_counts=$("${staging_env[@]}" psql -X -w -v ON_ERROR_STOP=1 -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" \
    -d "$staging_db" -At -c "$check_sql")
IFS='|' read -r staging_oid CORE_TABLE_COUNT TABLE_COUNT <<< "$table_counts"
echo "   Tables found: $TABLE_COUNT"
if [ "$CORE_TABLE_COUNT" != "3" ]; then
    echo "Restore is missing core TradeMeUp tables. The current database was not replaced." >&2
    exit 1
fi

echo ""

# Serialize cutovers then confirm the live name still refers to the database
# approved at the prompt. Active connections also make the rename roll back.
"${PSQL_CMD[@]}" -c "
    BEGIN ISOLATION LEVEL READ COMMITTED;
    SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('trademeup:restore:$DB_NAME'));
    DO \$restore\$
    BEGIN
        IF (SELECT oid FROM pg_catalog.pg_database WHERE datname = '$DB_NAME')
            IS DISTINCT FROM NULLIF('${original_oid:-0}'::oid, 0::oid) THEN
            RAISE EXCEPTION 'The target database changed during restore. Start a new restore to confirm the new target.';
        END IF;
        IF (SELECT oid FROM pg_catalog.pg_database WHERE datname = '$staging_db')
            IS DISTINCT FROM '$staging_oid'::oid THEN
            RAISE EXCEPTION 'The staging database differs from the verified database.';
        END IF;
        IF '${original_oid:-0}'::oid <> 0::oid THEN
            ALTER DATABASE $DB_NAME RENAME TO $previous_db;
            ALTER DATABASE $previous_db ALLOW_CONNECTIONS false;
        END IF;
        ALTER DATABASE $staging_db RENAME TO $DB_NAME;
    END
    \$restore\$;
    COMMIT;"
staging_created=false
role_created=false
if [ -n "$original_oid" ]; then
    echo "Previous database retained as '$previous_db' with connections disabled."
fi

printf '%s' "$DB_PASS" | python3 -c '
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlencode

path = Path(".env.local")
source = path if path.exists() else Path(".env.example")
lines = source.read_text(encoding="utf-8").splitlines()
lines = [line for line in lines if not line.startswith("DATABASE_URL=")]
password = quote(sys.stdin.read(), safe="")
user, host, port, name = sys.argv[1:]
if host.startswith("/"):
    endpoint = f"/{name}?" + urlencode({"host": host, "port": port})
else:
    if ":" in host:
        host = f"[{host}]"
    endpoint = f"{host}:{port}/{name}"
lines.append(f"DATABASE_URL=postgresql://{user}:{password}@{endpoint}")
with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
    temporary = Path(file.name)
    try:
        file.write("\n".join(lines) + "\n")
        file.close()
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
' "$DB_USER" "$DB_HOST" "$DB_PORT" "$DB_NAME"
unset DB_PASS escaped_pass

echo "================================================================================"
echo "✅ PostgreSQL Setup Complete!"
echo "================================================================================"
echo ""
echo "Database Details:"
echo "  Host:     $DB_HOST:$DB_PORT"
echo "  Database: $DB_NAME"
echo "  User:     $DB_USER"
echo "  Tables:   $TABLE_COUNT"
echo ""
echo "Next Steps:"
echo "  1. Test connection: python3 scripts/db/test_db_connection.py"
echo "  2. Start GUI:       ./scripts/runtime/start_gui.sh"
echo "  3. Run pipeline:    ./scripts/runtime/run_pipeline.sh"
echo ""
echo "Configuration saved in .env.local"
echo ""

# Only pause when a human is watching. Now that the dump path is an argument,
# this script can be driven from another script, where a blocking prompt on
# the success path would hang the caller forever.
if [ -t 0 ]; then
    read -p "Press enter to finish..."
fi
