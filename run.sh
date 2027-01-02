#!/usr/bin/env bash
# ============================================================================
# TradeMeUp - control script
# ============================================================================
#   ./run.sh install    create venv, prepare .env, build the images
#   ./run.sh start      update the images, bring the stack up, migrate the
#                       database and run the maintenance in the background
#   ./run.sh stop       shut the stack down
#   ./run.sh restart    update the images, stop, then start
#   ./run.sh full       stop, rebuild the images from scratch, then start
#                       (also: ./run.sh rebuild)
#   ./run.sh maintain   retrain the prediction model and score finished
#                       predictions now, in the foreground
#   ./run.sh backup     save the database to backups/ and check the file;
#                       changes nothing in the database
#   ./run.sh sync       use the same data on several computers, one at a time:
#                       status | push | takeover, see docs/setup/TWO_COMPUTERS.md
#   ./run.sh backtest   test and tune the algorithms on past news, in a database
#                       of its own: ./run.sh backtest --help
#   ./run.sh resimulate back up the database, then calculate the simulations
#                       again that still run
#   ./run.sh status     containers, published ports, venv
#   ./run.sh smoke      connectivity checks + the full test suite, per test
#                       (--quick skips the suite)
#   ./run.sh test       only the test suite, per test with failure detail
#   ./run.sh logs       follow everything live: container output and the
#                       app's own logs/*.log (--containers / --files to
#                       narrow, or name a service: ./run.sh logs api)
# ============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

VENV_DIR="$ROOT_DIR/venv"
VENV_PYTHON="$VENV_DIR/bin/python"
COMPOSE_TIMEOUT=180

# ---------------------------------------------------------------------------
# output helpers
# ---------------------------------------------------------------------------
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_RESET=$'\033[0m'; C_RED=$'\033[31m'; C_GREEN=$'\033[32m'
    C_YELLOW=$'\033[33m'; C_BLUE=$'\033[34m'; C_BOLD=$'\033[1m'
else
    C_RESET=; C_RED=; C_GREEN=; C_YELLOW=; C_BLUE=; C_BOLD=
fi

info() { printf '%s==>%s %s\n' "$C_BLUE" "$C_RESET" "$*"; }
ok()   { printf '  %sok%s   %s\n' "$C_GREEN" "$C_RESET" "$*"; }
warn() { printf '  %swarn%s %s\n' "$C_YELLOW" "$C_RESET" "$*"; }
fail() { printf '  %sFAIL%s %s\n' "$C_RED" "$C_RESET" "$*"; }
die()  { printf '%serror:%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; exit 1; }
head1() { printf '\n%s%s%s\n' "$C_BOLD" "$*" "$C_RESET"; }

# ---------------------------------------------------------------------------
# environment
# ---------------------------------------------------------------------------

require_docker() {
    command -v docker >/dev/null 2>&1 || die "docker is not installed"
    docker compose version >/dev/null 2>&1 || die "the 'docker compose' plugin is missing"
    docker info >/dev/null 2>&1 || die "the docker daemon is not reachable (is it running? are you in the 'docker' group?)"
}

# The image creates its user with a fixed uid. logs/ and models/ are bind
# mounts, so that uid has to match whoever owns them on the host or the
# container cannot write to them. Under sudo that is the calling user, not root.
build_args() {
    printf -- '--build-arg\nAPP_UID=%s\n--build-arg\nAPP_GID=%s\n' \
        "${SUDO_UID:-$(id -u)}" "${SUDO_GID:-$(id -g)}"
}

compose_build() {
    local extra=("$@") args=()
    mapfile -t args < <(build_args)
    docker compose build "${args[@]}" "${extra[@]}"
}

# The port compose resolves for a service, with docker-compose.override.yml
# and every other overlay folded in. Reading POSTGRES_PORT out of .env would
# report the wrong number whenever an override file replaces the port list.
configured_port() {
    local svc="$1" target="$2" fallback="$3" out=""
    if command -v python3 >/dev/null 2>&1; then
        out="$(docker compose config --format json 2>/dev/null | python3 -c '
import json, sys
try:
    cfg = json.load(sys.stdin)
except Exception:
    sys.exit(1)
svc, target = sys.argv[1], int(sys.argv[2])
for p in cfg.get("services", {}).get(svc, {}).get("ports", []):
    if int(p.get("target") or 0) == target:
        print(p.get("published") or "")
        break
' "$svc" "$target" 2>/dev/null)" || out=""
    fi
    if [ -n "$out" ]; then printf '%s' "$out"; else printf '%s' "$fallback"; fi
}

published_port() {
    # Prefer the mapping docker reports for the live container; fall back to the
    # resolved config when the stack is down.
    local svc="$1" port="$2" fallback="$3" out
    if out="$(docker compose port "$svc" "$port" 2>/dev/null)" && [ -n "$out" ]; then
        printf '%s' "${out##*:}"
    else
        configured_port "$svc" "$port" "$fallback"
    fi
}

api_url() {
    printf 'https://localhost:%s' "$(published_port proxy 8000 8000)"
}

gui_url() {
    printf 'https://localhost:%s' "$(published_port proxy 8050 8050)"
}

CA_FILE="${TRADEMEUP_CERT_DIR:-$ROOT_DIR/certs}/ca/ca.crt"

# The proxy serves HTTPS only and does not start without a certificate
ensure_certificates() {
    "$ROOT_DIR/scripts/docker/make-certificates.sh" || die "could not create the HTTPS certificates"
}

stack_running() {
    [ -n "$(docker compose ps --status running --quiet 2>/dev/null)" ]
}

# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------
ensure_env_file() (
    if [ -f "$ROOT_DIR/.env" ]; then
        ok ".env present"
        return
    fi
    [ -f "$ROOT_DIR/.env.example" ] || die ".env is missing and .env.example is not there to copy"

    local temporary generated=0
    temporary="$(mktemp "$ROOT_DIR/.env.install.XXXXXXXX")"
    trap 'rm -f -- "$temporary"' EXIT

    if command -v openssl >/dev/null 2>&1; then
        local secret pgpass redispass apipass workerpass dashboardpass
        secret="$(openssl rand -hex 32)"
        pgpass="$(openssl rand -hex 16)"
        redispass="$(openssl rand -hex 32)"
        apipass="$(openssl rand -hex 32)"
        workerpass="$(openssl rand -hex 32)"
        dashboardpass="$(openssl rand -hex 32)"
        sed -E '/^[[:space:]]*(SECRET_KEY|POSTGRES_PASSWORD|REDIS_PASSWORD|(API|WORKER|DASHBOARD)_POSTGRES_(USER|PASSWORD))=/d' \
            "$ROOT_DIR/.env.example" >"$temporary"
        printf '\nSECRET_KEY=%s\nPOSTGRES_PASSWORD=%s\nREDIS_PASSWORD=%s\n' "$secret" "$pgpass" "$redispass" >>"$temporary"
        printf 'API_POSTGRES_USER=trademeup_api\nAPI_POSTGRES_PASSWORD=%s\n' "$apipass" >>"$temporary"
        printf 'WORKER_POSTGRES_USER=trademeup_worker\nWORKER_POSTGRES_PASSWORD=%s\n' "$workerpass" >>"$temporary"
        printf 'DASHBOARD_POSTGRES_USER=trademeup_dashboard\nDASHBOARD_POSTGRES_PASSWORD=%s\n' "$dashboardpass" >>"$temporary"
        generated=1
    else
        cat "$ROOT_DIR/.env.example" >"$temporary"
    fi
    if ! ln -T -- "$temporary" "$ROOT_DIR/.env" 2>/dev/null; then
        [ -f "$ROOT_DIR/.env" ] || die "could not create .env"
        ok ".env present"
    elif [ "$generated" = 1 ]; then
        ok ".env created from .env.example with generated database and cache credentials"
    else
        warn ".env created from .env.example - configure database and Redis credentials before starting (openssl not found)"
    fi
)

# Docker would create a missing one for root, and the containers could not write to it
ensure_mounted_directories() {
    local dir
    for dir in logs models; do
        mkdir -p "$ROOT_DIR/$dir" || die "cannot create $dir"
        # Also one that an earlier start left to root
        [ -z "${SUDO_UID:-}" ] || [ "$(stat -c %u "$ROOT_DIR/$dir")" != 0 ] || chown "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$ROOT_DIR/$dir"
    done
}

# It holds the API keys and passwords
protect_env_file() {
    [ -f "$ROOT_DIR/.env" ] || return 0
    [ "$(stat -c %a "$ROOT_DIR/.env" 2>/dev/null)" != 600 ] || return 0
    if chmod 600 "$ROOT_DIR/.env" 2>/dev/null; then
        ok ".env is now readable for you only"
    else
        warn "other users of this computer can read .env"
    fi
}

check_port_conflicts() {
    command -v ss >/dev/null 2>&1 || return 0
    stack_running && return 0  # our own containers would show up as conflicts

    local conflict=0 name port
    for pair in "postgres:$(configured_port postgres 5432 5432)" \
                "redis:$(configured_port redis 6379 6379)" \
                "api:$(configured_port proxy 8000 8000)" \
                "gui:$(configured_port proxy 8050 8050)"; do
        name="${pair%%:*}"; port="${pair##*:}"
        if ss -ltn "sport = :${port}" 2>/dev/null | grep -q LISTEN; then
            fail "host port ${port} (${name}) is already in use"
            conflict=1
        fi
    done

    if [ "$conflict" -eq 1 ]; then
        warn "set POSTGRES_PORT / REDIS_PORT in .env, or edit docker-compose.override.yml"
        warn "these are host-side ports only - the containers always talk to each other internally"
    fi
    return 0
}

cmd_install() {
    local with_dev=0
    [ "${1:-}" = "--dev" ] && with_dev=1

    head1 "1/4  Python environment"
    command -v python3 >/dev/null 2>&1 || die "python3 is not installed"
    local pyver
    pyver="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
    case "$pyver" in
        3.1[1-9]|3.[2-9][0-9]|[4-9].*) ok "python $pyver" ;;
        *) die "python >= 3.11 required, found $pyver" ;;
    esac

    if [ ! -x "$VENV_PYTHON" ]; then
        info "creating venv in ./venv"
        python3 -m venv "$VENV_DIR"
    fi
    ok "venv ready"

    info "installing requirements.txt (this pulls torch via sentence-transformers)"
    # uv downloads in parallel. Embeddings run on the CPU, so skip the CUDA
    # packages of torch, which are several gigabytes.
    "$VENV_PYTHON" -m pip install --upgrade pip uv >/dev/null
    "$VENV_PYTHON" -m uv pip install --python "$VENV_PYTHON" --torch-backend cpu \
        -r "$ROOT_DIR/requirements.txt"
    if [ "$with_dev" -eq 1 ]; then
        info "installing dev tools"
        "$VENV_PYTHON" -m uv pip install --python "$VENV_PYTHON" ruff black mypy pre-commit ipython ipykernel
    fi
    ok "dependencies installed"

    head1 "2/4  Configuration"
    ensure_env_file

    ensure_certificates
    ok "HTTPS certificates ready"

    head1 "3/4  Docker"
    require_docker
    ok "docker daemon reachable"
    docker compose config --quiet || die "docker-compose.yml is invalid"
    ok "compose config valid"
    check_port_conflicts

    head1 "4/4  Images"
    compose_build
    ok "images built"

    printf '\n%sInstall complete.%s Next: ./run.sh start\n' "$C_GREEN" "$C_RESET"
}

# ---------------------------------------------------------------------------
# lifecycle
# ---------------------------------------------------------------------------
# The worker belongs to a Compose profile, which Compose ignores by default. Include
# it if it runs, or it would survive a stop and keep running old code.
include_running_worker() {
    if [ -n "$(docker compose --profile worker ps --status running --quiet worker 2>/dev/null)" ]; then
        export COMPOSE_PROFILES=worker
    fi
    if sync_configured; then
        export COMPOSE_PROFILES="${COMPOSE_PROFILES:+$COMPOSE_PROFILES,}sync"
    fi
}

# ---------------------------------------------------------------------------
# several computers with the same data, see scripts/sync.py
# ---------------------------------------------------------------------------
SYNC_DIR="${TRADEMEUP_SYNC_DIR:-$ROOT_DIR/data/sync}"
# For the service "sync", which writes its files as the user of the host
export TRADEMEUP_SYNC_DIR="$SYNC_DIR"
export SYNC_UID="${SUDO_UID:-$(id -u)}" SYNC_GID="${SUDO_GID:-$(id -g)}"

sync_configured() { [ -f "$SYNC_DIR/config.json" ]; }

# As the user also under sudo: root has neither the SSH key nor should it own the files
sync_tool() {
    if [ "$(id -u)" = 0 ] && [ -n "${SUDO_UID:-}" ]; then
        sudo -H -u "#$SUDO_UID" env TRADEMEUP_SYNC_DIR="$SYNC_DIR" python3 "$ROOT_DIR/scripts/sync.py" "$@"
    else
        python3 "$ROOT_DIR/scripts/sync.py" "$@"
    fi
}

# "on" if a pipeline runs, in whatever container: it holds this lock, see src/utils/pipeline_lock.py
pipeline_state() {
    pg_query "select case when count(*) > 0 then 'on' else 'off' end from pg_locks
        where locktype = 'advisory' and granted and classid = 1414354256 and objid = 1 and objsubid = 2
        and database = (select oid from pg_database where datname = current_database())" 2>/dev/null || echo off
}

sync_dump() {
    ( BACKUP_DIR="$SYNC_DIR/outbox" cmd_backup ) || return 1
    local found
    found="$(pg_query "select count(*) from pg_database where datname = current_database() || '_backtest'")" || return 1
    [ "$found" != 1 ] || ( BACKUP_DIR="$SYNC_DIR/outbox" BACKUP_SUFFIX=_backtest cmd_backup )
}

# Before a start: become the active computer and load the newest data if it is not here
sync_acquire() {
    sync_configured || return 0
    if [ "${SYNC:-}" = off ]; then
        warn "starting without the sync"
        sync_tool diverge
        return
    fi
    info "checking which computer is active"
    local action
    action="$(sync_tool acquire "$@")" || die "not started"
    if [[ "$action" == *" pipeline" ]] && [[ ",${COMPOSE_PROFILES:-}," != *,worker,* ]]; then
        export COMPOSE_PROFILES="${COMPOSE_PROFILES:+$COMPOSE_PROFILES,}worker"
        ok "the pipeline ran on the other computer and continues here"
    fi
    if [ "${action%% *}" = current ]; then
        ok "the newest data is already here"
        return
    fi
    docker compose down
    docker compose up -d --wait --wait-timeout "$COMPOSE_TIMEOUT" postgres || die "postgres did not start"
    info "keeping the previous data of this computer in backups/"
    ( cmd_backup ) || die "nothing was replaced, because the backup failed"
    sync_restore "" "$SYNC_DIR/inbox/live.backup" || die "the data could not be loaded; the previous data is unchanged"
    if [ -f "$SYNC_DIR/inbox/backtest.backup" ]; then
        sync_restore _backtest "$SYNC_DIR/inbox/backtest.backup" || die "the backtest data could not be loaded"
    fi
    sync_tool restored
    ok "data loaded"
}

sync_restore() {
    docker compose exec -T postgres sh -c "$(cat "$ROOT_DIR/scripts/docker/restore-dump.sh")" sh "$1" <"$2"
}

# At a stop: save the last state and let another computer continue
sync_release() {
    sync_configured && sync_tool owns || return 0
    [ -n "$(docker compose ps --status running --quiet postgres 2>/dev/null)" ] || {
        warn "postgres is not running - this computer stays the active one"
        return 0
    }
    local pipeline
    pipeline="$(pipeline_state)"  # before its container stops
    # Nothing may be written after the dump
    docker compose --profile worker stop proxy gui worker api sync
    if ! sync_dump; then
        warn "the data was not saved - this computer stays the active one"
    elif ! sync_tool push --release --pipeline "$pipeline"; then
        warn "not uploaded; the timer tries again while this computer is on and online"
    fi
}

cmd_sync() {
    case "${1:-status}" in
        status) sync_tool status ;;
        push)
            require_docker
            sync_configured || die "not set up: python3 scripts/sync.py setup NAME --remote URL"
            stack_running || die "the stack is not running - start it first with ./run.sh start"
            sync_dump || die "the data was not saved"
            sync_tool push --pipeline "$(pipeline_state)" "${@:2}" || die "the data was not uploaded"
            docker compose --profile sync up -d --build --no-deps sync
            ;;
        takeover)
            require_docker
            sync_configured || die "not set up: python3 scripts/sync.py setup NAME --remote URL"
            include_running_worker
            sync_acquire --takeover
            update_images
            start_stack
            ;;
        *) die "usage: ./run.sh sync [status|push [--force]|takeover]" ;;
    esac
}

# Code and migrations are part of the image, so an old image runs old code.
# Unchanged layers come from the cache.
update_images() {
    info "updating images"
    if compose_build; then
        ok "images up to date"
    else
        warn "build failed (offline?) - continuing with the existing images"
    fi
}

# The containers run the backtest jobs: a restart ends an analysis halfway
keep_backtest_alive() {
    [ "${FORCE:-}" != 1 ] || return 0
    local busy
    busy=$(pg_query "select count(*) > 0 from pg_locks l join pg_database d on d.oid = l.database
        where l.locktype = 'advisory' and d.datname like '%\_backtest'" 2>/dev/null) || return 0
    [ "$busy" != t ] || die "a backtest is fetching or analysing news and would be aborted.
       Wait until it is done, or go on anyway: FORCE=1 ./run.sh $1"
}

cmd_start() {
    require_docker
    keep_backtest_alive start
    include_running_worker
    sync_acquire
    update_images
    start_stack
}

# The initialization container migrates the database before the API starts.
start_stack() {
    check_port_conflicts
    protect_env_file
    ensure_mounted_directories
    ensure_certificates
    info "starting stack"
    if ! docker compose up -d --wait --wait-timeout "$COMPOSE_TIMEOUT"; then
        fail "stack did not come up healthy"
        docker compose ps
        printf '\nlast lines from each service:\n'
        docker compose logs --tail 25
        if sync_configured && sync_tool owns; then
            warn "this computer is now the active one - ./run.sh stop hands the data back"
        fi
        return 1
    fi
    ok "all services healthy, database migrated"
    start_maintenance
    cmd_status
    pipeline_hint
    printf '\nrun %s./run.sh smoke%s to verify connectivity\n' "$C_BOLD" "$C_RESET"
}

# Price downloads can take minutes, so start does not wait for this.
# A pipeline started in the GUI ends with its container, the worker does not
pipeline_hint() {
    head1 "Pipeline"
    if [[ ",${COMPOSE_PROFILES:-}," == *,worker,* ]]; then
        ok "the worker collects and analyses news"
        return
    fi
    warn "not running - no news is collected until you start it:"
    printf '         click "Start Auto" in the GUI (again after every restart), or\n'
    # --build: the worker has an image of its own, which may be old
    printf '         %sdocker compose --profile worker up -d --build worker (survives ./run.sh restart)\n' \
        "${SUDO_UID:+sudo }"
}

start_maintenance() {
    if docker compose exec -d gui \
        sh -c 'exec sh /app/scripts/docker/maintain.sh >/app/logs/maintenance.log 2>&1'; then
        ok "model training and scoring run in the background (logs/maintenance.log)"
    else
        warn "could not start the maintenance - run ./run.sh maintain"
    fi
}

cmd_maintain() {
    require_docker
    stack_running || die "the stack is not running - start it first with ./run.sh start"
    docker compose exec -T gui sh /app/scripts/docker/maintain.sh --force
}

# In the container, because only there the key of the language model is set
cmd_backtest() {
    require_docker
    stack_running || die "the stack is not running - start it first with ./run.sh start"
    # A container of its own with the code of the checkout: a changed algorithm
    # can be tested without a restart, and the running pipeline goes on
    local mounts=() dir
    for dir in src scripts config migrations; do
        mounts+=(-v "$ROOT_DIR/$dir:/app/$dir:ro")
    done
    docker compose run --rm --no-deps -T "${mounts[@]}" gui python scripts/backtest.py "$@"
}

cmd_resimulate() {
    require_docker
    stack_running || die "the stack is not running - start it first with ./run.sh start"
    ( cmd_backup ) || die "nothing was calculated, because the backup failed"
    local mounts=() dir
    for dir in src scripts config; do
        mounts+=(-v "$ROOT_DIR/$dir:/app/$dir:ro")
    done
    docker compose run --rm --no-deps -T "${mounts[@]}" gui python scripts/resimulate_all.py --open "$@"
}

cmd_backup() (
    require_docker
    [ -n "$(docker compose ps --status running --quiet postgres 2>/dev/null)" ] \
        || die "postgres is not running - start the stack first with ./run.sh start"

    local dir="${BACKUP_DIR:-$ROOT_DIR/backups}" file partial created_dir=0
    umask 077  # the dump holds everything the database does
    if [ ! -d "$dir" ]; then
        # "set -e" is off while a caller checks the result of this function
        mkdir -p -- "$dir" || die "cannot create $dir"
        created_dir=1
    fi
    partial="$(mktemp "$dir/.trademeup-partial.XXXXXXXX")" || die "cannot write to $dir"
    trap 'rm -f -- "$partial"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    file="$dir/trademeup${BACKUP_SUFFIX:-}-$(date +%Y%m%d-%H%M%S)-${partial##*.}.backup"

    info "saving the database"
    # The variables are those of the container
    # shellcheck disable=SC2016
    if ! docker compose exec -T postgres \
        sh -c 'exec pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB$1"' sh "${BACKUP_SUFFIX:-}" >"$partial"; then
        die "the backup failed"
    fi
    # Reads the whole file; listing its contents would not notice a missing end
    if [ ! -s "$partial" ] \
        || ! docker compose exec -T postgres pg_restore -f /dev/null <"$partial"; then
        die "the backup is not readable and was discarded"
    fi
    if [ -n "${SUDO_UID:-}" ]; then
        if [ "$created_dir" = 1 ]; then
            chown -h -- "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$dir"
        fi
        chown -h -- "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$partial"
    fi
    # Publish a verified dump atomically and fail if its destination exists.
    ln -T -- "$partial" "$file" || die "the backup could not be saved as $file"
    ok "$file ($(du -h "$file" | cut -f1))"
)

cmd_stop() {
    require_docker
    [ "${1:-}" = keep-active ] || keep_backtest_alive stop
    include_running_worker
    [ "${1:-}" = keep-active ] || sync_release
    info "stopping stack"
    docker compose down
    ok "stopped (the postgres volume is kept - use 'docker compose down -v' to wipe it)"
}

cmd_restart() {
    require_docker
    keep_backtest_alive restart
    include_running_worker
    sync_acquire
    update_images  # before stopping, to keep the downtime short
    cmd_stop keep-active
    start_stack
}

cmd_rebuild() {
    require_docker
    keep_backtest_alive "$1"
    include_running_worker
    sync_acquire
    info "rebuilding images without cache"
    docker compose down
    compose_build --no-cache
    ok "images rebuilt"
    start_stack
}

cmd_status() {
    require_docker
    head1 "Containers"
    docker compose ps --format 'table {{.Name}}\t{{.Service}}\t{{.Status}}' 2>/dev/null || docker compose ps

    head1 "Endpoints"
    if stack_running; then
        printf '  api      %s\n' "$(api_url)"
        printf '  docs     %s/docs\n' "$(api_url)"
        printf '  gui      %s\n' "$(gui_url)"
        printf '  CA       %s (import it once in your browser)\n' "$CA_FILE"
        printf '  postgres 127.0.0.1:%s\n' "$(published_port postgres 5432 5432)"
        printf '  redis    127.0.0.1:%s\n' "$(published_port redis 6379 6379)"
    else
        printf '  stack is not running\n'
    fi

    head1 "Host environment"
    if [ -x "$VENV_PYTHON" ]; then
        ok "venv: $("$VENV_PYTHON" --version 2>&1)"
    else
        warn "no venv - run ./run.sh install if you want to run the app outside docker"
    fi
    [ -f "$ROOT_DIR/.env" ] && ok ".env present" || warn ".env missing"
}

# Everything the program writes, live and in one stream.
#
# Container stdout is only half of it: the pipeline and the dashboard also
# write to logs/*.log, which is bind-mounted from the host. Following just one
# of the two sources shows a partial picture, and the gap is easy to miss
# because both look complete on their own.
cmd_logs() {
    require_docker

    local files_only=0 containers_only=0
    case "${1:-}" in
        --files)      files_only=1; shift ;;
        --containers) containers_only=1; shift ;;
    esac

    # A named service is a request for that container alone; hand it to
    # compose unchanged so its own flags keep working.
    if [ $# -gt 0 ]; then
        docker compose logs -f --tail 100 "$@"
        return
    fi

    local pids=()

    # `tail | sed &` leaves two children but $! names only sed, so killing the
    # recorded pids alone would strand every tail. Everything started here is
    # a direct child of this shell, so sweep those too.
    stop_followers() {
        local pid
        for pid in "${pids[@]}"; do
            kill "$pid" 2>/dev/null
        done
        pkill -P $$ 2>/dev/null
        wait 2>/dev/null
        return 0
    }
    trap 'stop_followers; exit 0' INT TERM

    if [ "$files_only" -eq 0 ]; then
        docker compose logs -f --tail 50 &
        pids+=($!)
    fi

    if [ "$containers_only" -eq 0 ]; then
        local logfile label found=0
        for logfile in "$ROOT_DIR"/logs/*.log; do
            [ -f "$logfile" ] || continue
            found=1
            label="$(basename "$logfile" .log)"
            # -F keeps following across the truncation and rotation the app
            # does; sed -u so lines are not held back in a pipe buffer.
            tail -n 50 -F "$logfile" 2>/dev/null | sed -u "s|^|${label}  \||" &
            pids+=($!)
        done
        if [ "$found" -eq 0 ] && [ "$files_only" -eq 1 ]; then
            warn "no log files in logs/ yet - the app writes them once it runs"
        fi
    fi

    if [ "${#pids[@]}" -eq 0 ]; then
        warn "nothing to follow"
        return 0
    fi

    wait
}

# ---------------------------------------------------------------------------
# smoke
# ---------------------------------------------------------------------------
SMOKE_FAILURES=0

check() {
    local name="$1"; shift
    local out status=0
    out="$("$@" 2>&1)" || status=$?
    if [ "$status" -eq 0 ]; then
        if [ -n "$out" ]; then ok "$name -> $(printf '%s' "$out" | tr '\n' ' ' | cut -c1-90)"
        else ok "$name"; fi
    else
        fail "$name"
        [ -n "$out" ] && printf '%s\n' "$out" | sed 's/^/       /'
        SMOKE_FAILURES=$((SMOKE_FAILURES + 1))
    fi
    return 0
}

TESTS_PASSED=0
TESTS_FAILED=0
TESTS_SKIPPED=0

# Use the deployed code with an isolated database and working directory.
# Write only the JUnit report to stdout, leaving setup and pytest output on stderr.
run_isolated_tests() (
    local test_db="$1" created=false status
    cleanup_test_db() {
        if [ "$created" = true ]; then
            docker compose exec -T postgres sh -c 'dropdb -w -U "$POSTGRES_USER" -- "$1"' sh "$test_db" || exit 3
        fi
    }
    trap cleanup_test_db EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    docker compose exec -T postgres sh -c 'createdb -w -U "$POSTGRES_USER" -- "$1"' sh "$test_db" || exit 3
    created=true
    docker compose exec -T postgres sh -c '
        psql -X -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f /docker-entrypoint-initdb.d/init.sql
    ' sh "$test_db" >&2 || exit 3

    status=0
    docker compose run --rm --no-deps -T \
        -e POSTGRES_DB="$test_db" -e REDIS_URL=redis://127.0.0.1:1/0 -e MODEL_PATH=./models \
        -e LLM_PROVIDER=openai -e OPENAI_API_KEY=test-key -e OPENAI_BASE_URL=http://127.0.0.1:1 \
        -e ANTHROPIC_API_KEY= -e NEWS_API_KEY= -e ALPHA_VANTAGE_KEY= \
        -e API_POSTGRES_USER= -e API_POSTGRES_PASSWORD= \
        -e WORKER_POSTGRES_USER= -e WORKER_POSTGRES_PASSWORD= \
        -e DASHBOARD_POSTGRES_USER= -e DASHBOARD_POSTGRES_PASSWORD= \
        -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 \
        db-init sh /app/scripts/docker/run-isolated-tests.sh "$test_db" || status=$?
    return "$status"
)

run_test_suite() {
    local output_dir logfile xml details collected status=0
    output_dir="$(mktemp -d)"
    logfile="$output_dir/pytest.log"
    xml="$output_dir/junit.xml"
    details="$output_dir/details.txt"

    run_isolated_tests "trademeup_test_${output_dir##*.}" >"$xml" 2>"$logfile" || status=$?
    if [ "$status" -gt 1 ]; then
        fail "the isolated suite could not complete or clean up"
        tail -30 "$logfile" | sed 's/^/       /'
        SMOKE_FAILURES=$((SMOKE_FAILURES + 1))
        rm -rf -- "$output_dir"
        return 0
    fi

    local verdict name reason
    while IFS=$'\t' read -r verdict name reason; do
        case "$verdict" in
            PASS) ok "$name"; TESTS_PASSED=$((TESTS_PASSED + 1)) ;;
            FAIL) fail "$name${reason:+ - $reason}"; TESTS_FAILED=$((TESTS_FAILED + 1)) ;;
            SKIP) warn "$name${reason:+ - $reason}"; TESTS_SKIPPED=$((TESTS_SKIPPED + 1)) ;;
        esac
    done < <(python3 "$ROOT_DIR/scripts/lib/junit_report.py" "$xml" "$details" 2>/dev/null || true)

    collected=$((TESTS_PASSED + TESTS_FAILED + TESTS_SKIPPED))
    if [ "$collected" -eq 0 ]; then
        # No report at all: pytest died before it could run anything, usually a
        # collection error. Its own output is the only thing worth showing.
        fail "the suite did not run"
        tail -30 "$logfile" | sed 's/^/       /'
        SMOKE_FAILURES=$((SMOKE_FAILURES + 1))
        rm -rf -- "$output_dir"
        return 0
    fi

    printf '\n  %d tests: %d passed, %d failed, %d skipped\n' \
        "$collected" "$TESTS_PASSED" "$TESTS_FAILED" "$TESTS_SKIPPED"

    if [ "$TESTS_FAILED" -gt 0 ]; then
        printf '\n%sWhy they failed%s\n' "$C_BOLD" "$C_RESET"
        sed 's/^/  /' "$details"
        SMOKE_FAILURES=$((SMOKE_FAILURES + TESTS_FAILED))
    fi

    rm -rf -- "$output_dir"
    return 0
}

# Run one SQL statement as the application role. The statement travels as an
# environment variable so it never has to survive a second round of shell
# quoting inside the container.
pg_query() {
    docker compose exec -T -e SQL="$1" postgres \
        sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$SQL"'
}

# Each check is a function so the quoting stays readable.
smoke_compose_valid()  { docker compose config --quiet; }
smoke_pg_role()        { pg_query "select current_user"; }
smoke_pg_schema()      { pg_query "select count(*) || ' tables in public' from pg_tables where schemaname = 'public'"; }
smoke_pg_extensions()  { pg_query "select string_agg(extname, ',') from pg_extension where extname in ('vector', 'uuid-ossp')"; }
smoke_redis_ping() {
    docker compose exec -T redis trademeup-redis-entrypoint healthcheck
}
smoke_api_to_pg()      { docker compose exec -T api python -c "import psycopg;
from src.config.settings import settings;
c=psycopg.connect(settings.database_url);
print(c.execute('select 1').fetchone()[0] and 'connected')"; }
smoke_gui_to_redis()   { docker compose exec -T gui python -c "
from urllib.parse import urlsplit;
import redis;
from src.config.settings import settings;
u=settings.redis_url;
assert urlsplit(u).hostname not in {'localhost', '127.0.0.1', '::1'}, 'REDIS_URL points at the container itself';
assert redis.from_url(u, password=settings.redis_password.get_secret_value() or None).ping();
print('connected')"; }
smoke_alembic()        { docker compose run --rm --no-deps -T db-init sh -c "alembic current 2>/dev/null | grep -q head && echo 'at head'"; }
smoke_api_health()     { curl -fsS --cacert "$CA_FILE" --max-time 10 "$(api_url)/health"; }
smoke_api_ready()      { curl -fsS --cacert "$CA_FILE" --max-time 10 "$(api_url)/ready"; }
smoke_api_v1()         { curl -fsS --cacert "$CA_FILE" -o /dev/null -w '%{http_code}' --max-time 10 "$(api_url)/docs"; }
smoke_gui_http() {
    local status
    status="$(curl -sS --cacert "$CA_FILE" -o /dev/null -w '%{http_code}' --max-time 15 "$(gui_url)/")" || return 1
    printf '%s\n' "$status"
    [ "$status" = 200 ] || [ "$status" = 401 ]
}

# Plain HTTP must lead to HTTPS and never to an answer of the application
smoke_http_redirect() {
    local url out
    url="$(gui_url)"
    out="$(curl -sS -o /dev/null -w '%{http_code} %{redirect_url}' --max-time 10 "http://${url#https://}/")" || return 1
    printf '%s\n' "$out"
    [[ "$out" == "307 https://"* ]]
}

cmd_test() {
    require_docker
    stack_running || die "the stack is not running - start it first with ./run.sh start"
    head1 "Test suite"
    run_test_suite
    printf '\n'
    # Also counts a suite that did not run at all
    [ "$SMOKE_FAILURES" -eq 0 ] || return 1
    printf '%sall tests passed%s\n' "$C_GREEN" "$C_RESET"
}

cmd_smoke() {
    local run_tests=1
    [ "${1:-}" = "--quick" ] && run_tests=0

    require_docker
    if ! stack_running; then
        die "the stack is not running - start it first with ./run.sh start"
    fi
    command -v curl >/dev/null 2>&1 || warn "curl not found, skipping the HTTP checks"

    head1 "Configuration"
    check "compose config parses"           smoke_compose_valid

    head1 "Postgres"
    check "login as the application role"   smoke_pg_role
    check "schema present"                  smoke_pg_schema
    check "extensions installed"            smoke_pg_extensions

    head1 "Redis"
    check "redis responds to ping"          smoke_redis_ping

    head1 "Container to container"
    check "api reaches postgres"            smoke_api_to_pg
    check "gui reaches redis"               smoke_gui_to_redis
    check "migrations at head"              smoke_alembic

    if command -v curl >/dev/null 2>&1; then
        head1 "Host to container"
        check "api /health"                 smoke_api_health
        check "api /ready"                  smoke_api_ready
        check "api /docs"                   smoke_api_v1
        check "gui responds"                smoke_gui_http
        check "plain http is redirected"    smoke_http_redirect
    fi

    if [ "$run_tests" -eq 1 ]; then
        head1 "Test suite"
        run_test_suite
    else
        head1 "Test suite"
        warn "skipped (--quick)"
    fi

    printf '\n'
    if [ "$SMOKE_FAILURES" -eq 0 ]; then
        printf '%sall smoke checks passed%s\n' "$C_GREEN" "$C_RESET"
        return 0
    fi
    printf '%s%d smoke check(s) failed%s\n' "$C_RED" "$SMOKE_FAILURES" "$C_RESET"
    return 1
}

# ---------------------------------------------------------------------------
usage() {
    # Print the header comment block: from line 2 up to the first line that is
    # not a comment, minus that line. Survives edits to the block's length.
    sed -n '2,/^[^#]/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

main() {
    local cmd="${1:-}"
    [ $# -gt 0 ] && shift || true
    case "$cmd" in
        install) cmd_install "$@" ;;
        start)   cmd_start ;;
        stop)    cmd_stop ;;
        restart) cmd_restart ;;
        full|rebuild) cmd_rebuild "$cmd" ;;
        maintain) cmd_maintain ;;
        backup)  cmd_backup ;;
        sync)    cmd_sync "$@" ;;
        backtest) cmd_backtest "$@" ;;
        resimulate) cmd_resimulate "$@" ;;
        status)  cmd_status ;;
        smoke)   cmd_smoke "$@" ;;
        test)    cmd_test ;;
        logs)    cmd_logs "$@" ;;
        ""|-h|--help|help) usage ;;
        *) printf '%sunknown command: %s%s\n\n' "$C_RED" "$cmd" "$C_RESET" >&2; usage >&2; exit 2 ;;
    esac
}

main "$@"
