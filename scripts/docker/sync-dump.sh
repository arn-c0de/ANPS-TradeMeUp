#!/bin/sh
# Saves the live database every hour for scripts/sync.py, which uploads the file
# from the host: this container does not have the SSH key.
#   /outbox/alive   written every minute, tells that the stack is running
#   /outbox/pipeline  "on" or "off", whether the pipeline runs
#   /outbox/fenced  written by sync.py when another computer has taken over
set -u
umask 077
export PGHOST="$POSTGRES_HOST" PGUSER="$POSTGRES_USER" PGPASSWORD="$POSTGRES_PASSWORD" PGDATABASE="$POSTGRES_DB"
trap 'exit 0' TERM INT

# The same row that the pause button writes, see src/utils/pipeline_control.py
pause_pipeline() {
    psql -X -q -v ON_ERROR_STOP=1 -c "
        INSERT INTO system_logs (timestamp, level, source, component, message)
        SELECT now(), 'WARNING', 'control', 'pipeline_pause', 'Paused: another computer has taken over'
        WHERE NOT EXISTS (SELECT 1 FROM system_logs WHERE component = 'pipeline_pause')"
}

# The lock that a running pipeline holds, see src/utils/pipeline_lock.py
note_pipeline() {
    running=$(psql -X -At -c "
        SELECT CASE WHEN count(*) > 0 THEN 'on' ELSE 'off' END FROM pg_locks
        WHERE locktype = 'advisory' AND granted AND classid = 1414354256 AND objid = 1 AND objsubid = 2
          AND database = (SELECT oid FROM pg_database WHERE datname = current_database())") || return 0
    echo "$running" >/outbox/pipeline
}

dump() {
    partial=/outbox/.partial
    file="/outbox/trademeup-$(date +%Y%m%d-%H%M%S)-hourly.backup"
    if pg_dump -Fc -f "$partial" && pg_restore -f /dev/null "$partial"; then
        mv "$partial" "$file"
        # Only the newest is uploaded
        for old in /outbox/trademeup-*-hourly.backup; do
            [ "$old" = "$file" ] || rm -f "$old"
        done
    else
        rm -f "$partial"
        echo "the hourly dump failed" >&2
    fi
}

minutes=0
while :; do
    touch /outbox/alive
    note_pipeline
    if [ -e /outbox/fenced ]; then
        pause_pipeline
    elif [ "$minutes" -ge "${SYNC_INTERVAL_MINUTES:-60}" ]; then
        dump
        minutes=0
    fi
    sleep 60 &
    wait $!
    minutes=$((minutes + 1))
done
