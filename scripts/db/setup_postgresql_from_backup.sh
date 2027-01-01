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

# Resolve the repository root from the script's own location, matching the
# other scripts here. The .env.local handling further down reads and writes
# repo-relative paths, so running this from anywhere else used to create the
# file in whatever directory you happened to be standing in.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

DB_NAME="trademeup"
DB_USER="trademeup_user"
DB_HOST="localhost"
DB_PORT="${PGPORT:-5432}"

# Where the dump lives is a property of the machine, not of the project, so it
# is passed in rather than hardcoded to one contributor's external drive.
BACKUP_FILE="${1:-${TRADEMEUP_BACKUP_FILE:-}}"

if [ -z "$BACKUP_FILE" ]; then
    cat <<USAGE
Usage: $(basename "$0") <backup-file>
   or: TRADEMEUP_BACKUP_FILE=<backup-file> $(basename "$0")

Restores into a staging database and switches it to '$DB_NAME' after verification.
Accepts a trusted pg_dump custom-format dump or plain SQL file.
USAGE
    exit 2
fi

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
if ! pg_isready -h $DB_HOST -p $DB_PORT &> /dev/null; then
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
            if ! pg_isready -h $DB_HOST -p $DB_PORT &> /dev/null; then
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
    PSQL_CMD=(sudo -u postgres "${PSQL_CMD[@]}")
fi

restore_tmp=$(mktemp -d)
staging_created=false
role_created=false
restore_id=$(openssl rand -hex 8)
staging_db="${DB_NAME}_restore_${restore_id}"
previous_db="${DB_NAME}_previous_${restore_id}"

cleanup_restore() {
    if [ "$staging_created" = true ]; then
        "${PSQL_CMD[@]}" -q -c "DROP DATABASE IF EXISTS $staging_db;" || true
    fi
    if [ "$role_created" = true ]; then
        "${PSQL_CMD[@]}" -q -c "DROP ROLE IF EXISTS $DB_USER;" || true
    fi
    rm -f -- "$restore_tmp/pgpass"
    rmdir -- "$restore_tmp"
}
trap cleanup_restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

database_exists=$("${PSQL_CMD[@]}" -Atc "SELECT 1 FROM pg_database WHERE datname = '$DB_NAME'")
if [ "$database_exists" = "1" ]; then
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
printf '%s:%s:%s:%s:%s\n' "$DB_HOST" "$DB_PORT" "$staging_db" "$DB_USER" "$escaped_pass" > "$restore_tmp/pgpass"
export PGPASSFILE="$restore_tmp/pgpass"
unset PGPASSWORD

# Prove the staging connection reaches the same server as the administrative session.
"${PSQL_CMD[@]}" -c "CREATE DATABASE $staging_db OWNER $DB_USER;"
staging_created=true
psql -X -w -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$staging_db" -Atc "SELECT 1" >/dev/null

# Import backup
echo "📥 Importing backup (this may take a few minutes)..."
echo ""

# Check backup format
BACKUP_FORMAT=$(file -b -- "$BACKUP_FILE")
echo "Backup format: $BACKUP_FORMAT"
echo ""

# Try different import methods
if [[ "$BACKUP_FORMAT" == *"custom"* ]]; then
    pg_restore --no-password --single-transaction --no-owner --no-privileges \
        -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$staging_db" \
        "$BACKUP_FILE" 2>&1 | tail -30
    RESTORE_EXIT=${PIPESTATUS[0]}
else
    echo "Using psql for plain SQL dump..."
    psql -X -w -v ON_ERROR_STOP=1 --single-transaction \
        -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$staging_db" \
        -f "$BACKUP_FILE" 2>&1 | tail -30
    RESTORE_EXIT=${PIPESTATUS[0]}
fi

echo ""
if [ $RESTORE_EXIT -eq 0 ]; then
    echo "✅ Backup imported successfully"
else
    echo "⚠️  Import completed with exit code: $RESTORE_EXIT"
    echo "   Restore failed. Review the PostgreSQL output above."
    exit "$RESTORE_EXIT"
fi
echo ""

# Verify data
echo "🔍 Verifying import..."
TABLE_COUNT=$(psql -X -w -h $DB_HOST -p $DB_PORT -U $DB_USER -d "$staging_db" -t -c "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public';")
echo "   Tables found: $TABLE_COUNT"
if [ "$TABLE_COUNT" -eq 0 ]; then
    echo "Restore produced no tables in the public schema."
    exit 1
fi

if [ "$TABLE_COUNT" -gt 0 ]; then
    echo ""
    echo "📊 Sample table counts:"
    psql -X -w -h $DB_HOST -p $DB_PORT -U $DB_USER -d "$staging_db" -c "
        SELECT 
            schemaname,
            tablename,
            n_live_tup as row_count
        FROM pg_stat_user_tables
        ORDER BY n_live_tup DESC
        LIMIT 10;
    " 2>/dev/null || echo "   (Table statistics not available yet)"
fi
echo ""

# Rename both databases in one transaction. If a database still has active
# connections, PostgreSQL refuses the rename and rolls back the switch.
if [ "$database_exists" = "1" ]; then
    "${PSQL_CMD[@]}" -c "BEGIN; ALTER DATABASE $DB_NAME RENAME TO $previous_db; ALTER DATABASE $staging_db RENAME TO $DB_NAME; COMMIT;"
    echo "Previous database retained as '$previous_db'."
else
    "${PSQL_CMD[@]}" -c "ALTER DATABASE $staging_db RENAME TO $DB_NAME;"
fi
staging_created=false
role_created=false

printf '%s' "$DB_PASS" | python3 -c '
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

path = Path(".env.local")
source = path if path.exists() else Path(".env.example")
lines = source.read_text(encoding="utf-8").splitlines()
lines = [line for line in lines if not line.startswith("DATABASE_URL=")]
password = quote(sys.stdin.read(), safe="")
user, host, port, name = sys.argv[1:]
lines.append(f"DATABASE_URL=postgresql://{user}:{password}@{host}:{port}/{name}")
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
