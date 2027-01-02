#!/bin/bash
# Render the screenshots of the README from made-up data.
#
#   scripts/dev/render_screenshots.sh                   # all tabs
#   scripts/dev/render_screenshots.sh dashboard,graph   # only these
#   REF=some-branch OUT=/tmp/shots scripts/dev/render_screenshots.sh
#
# Shows the last commit (REF), not uncommitted changes. Everything runs in a
# temporary directory with an empty PostgreSQL of its own: neither .env, nor the
# configured database, Redis, logs or a language model are touched, and prices are
# invented. Needs the PostgreSQL server programs, Chromium and the virtualenv;
# Chromium loads Bootstrap from its CDN.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
tabs=${1:-dashboard,charts,news,predictions,simulations,statistics,portfolio,calendar,strategies,graph}
out=$(realpath -m "${OUT:-$root/images/screenshots}")

bin=$(dirname "$(command -v initdb || ls /usr/lib/postgresql/*/bin/initdb 2>/dev/null | sort -V | tail -1)")
if [ ! -x "$bin/initdb" ]; then
    echo "PostgreSQL server programs not found (initdb)" >&2
    exit 1
fi
python=$root/venv/bin/python
[ -x "$python" ] || python=python3

dir=$(mktemp -d "${TMPDIR:-/tmp}/trademeup-screenshots.XXXXXX")
app=""
cleanup() {
    if [ -n "$app" ]; then
        kill "$app" 2>/dev/null || true
        wait "$app" 2>/dev/null || true
    fi
    "$bin/pg_ctl" -D "$dir/data" -m immediate stop >/dev/null 2>&1 || true
    rm -rf "$dir"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

mkdir -p "$dir/app/logs" "$out"
git -C "$root" archive "${REF:-HEAD}" | tar -x -C "$dir/app"

read -r db_port app_port < <("$python" -c '
import socket
a, b = socket.socket(), socket.socket()
a.bind(("127.0.0.1", 0)); b.bind(("127.0.0.1", 0))
print(a.getsockname()[1], b.getsockname()[1])')
"$bin/initdb" -D "$dir/data" -U demo -A trust -E UTF8 >"$dir/initdb.log"
"$bin/pg_ctl" -D "$dir/data" -w -l "$dir/server.log" \
    -o "-p $db_port -c listen_addresses=127.0.0.1 -c unix_socket_directories='' -c fsync=off" start >/dev/null
"$bin/createdb" -h 127.0.0.1 -p "$db_port" -U demo screenshots

# Ports that answer nothing keep the demo away from Redis, language models and the internet
cd "$dir/app"
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$dir/app"
export DATABASE_URL="postgresql://demo@127.0.0.1:$db_port/screenshots" POSTGRES_HOST=""
export REDIS_URL=redis://127.0.0.1:9/0 LLM_PROVIDER=ollama OLLAMA_BASE_URL=http://127.0.0.1:9
export OPENAI_API_KEY=none ANTHROPIC_API_KEY=none
"$python" -m alembic upgrade head >"$dir/migrations.log" 2>&1 || { tail -20 "$dir/migrations.log" >&2; exit 1; }
"$python" "$here/screenshots/seed.py"

http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 no_proxy=127.0.0.1 \
    "$python" "$here/screenshots/app.py" "$app_port" >"$dir/app.log" 2>&1 &
app=$!
for _ in $(seq 120); do
    (: >"/dev/tcp/127.0.0.1/$app_port") 2>/dev/null && break
    kill -0 "$app" 2>/dev/null || break
    sleep 0.25
done
if ! (: >"/dev/tcp/127.0.0.1/$app_port") 2>/dev/null; then
    tail -20 "$dir/app.log" >&2
    exit 1
fi

"$python" "$here/screenshots/capture.py" "http://127.0.0.1:$app_port" "$out" "$tabs"
