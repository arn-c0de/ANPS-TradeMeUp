#!/bin/bash
# Run the tests with a PostgreSQL of their own, so that none is skipped.
#
#   scripts/dev/test_with_database.sh                 # the whole suite
#   scripts/dev/test_with_database.sh tests/test_x.py # anything pytest accepts
#
# Starts an empty server in a temporary directory, applies all migrations and
# removes it again. It never connects to the configured database, and language
# models are switched off, so no test can cost money. Needs the PostgreSQL
# server programs (Debian/Ubuntu: package "postgresql"), but not pgvector.
set -euo pipefail
cd "$(dirname "$0")/../.."

bin=$(dirname "$(command -v initdb || ls /usr/lib/postgresql/*/bin/initdb 2>/dev/null | sort -V | tail -1)")
if [ ! -x "$bin/initdb" ]; then
    echo "PostgreSQL server programs not found (initdb)" >&2
    exit 1
fi
python=venv/bin/python
[ -x "$python" ] || python=python3

dir=$(mktemp -d "${TMPDIR:-/tmp}/trademeup-test-db.XXXXXX")
cleanup() {
    "$bin/pg_ctl" -D "$dir/data" -m immediate stop >/dev/null 2>&1 || true
    rm -rf "$dir"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

port=$("$python" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
"$bin/initdb" -D "$dir/data" -U tester -A trust -E UTF8 >"$dir/initdb.log"
"$bin/pg_ctl" -D "$dir/data" -w -l "$dir/server.log" \
    -o "-p $port -c listen_addresses=127.0.0.1 -c unix_socket_directories='' -c fsync=off" start >/dev/null

# The environment wins over .env.local
export DATABASE_URL="postgresql://tester@127.0.0.1:$port/postgres" POSTGRES_HOST=""
export LLM_PROVIDER=ollama OLLAMA_BASE_URL=http://127.0.0.1:9 OPENAI_API_KEY=none ANTHROPIC_API_KEY=none

if ! "$python" -m alembic upgrade head >"$dir/migrations.log" 2>&1; then
    tail -20 "$dir/migrations.log" >&2
    exit 1
fi
"$python" -m pytest -q "${@:-tests}"
