#!/bin/sh
# Replaces the database with the dump on stdin. run.sh passes this text to a shell in
# the postgres container; $1 is the suffix of the database, empty for the live one.
#
# Restores next to the database and swaps the names only when that is complete.
# Owners and permissions are left out: db-init sets them for the logins of this computer.
set -eu
export PGOPTIONS="-c client_min_messages=warning"
db="$POSTGRES_DB${1:-}" new="$POSTGRES_DB${1:-}_incoming" old="$POSTGRES_DB${1:-}_replaced"

admin() { psql -X -q -At -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres "$@"; }

admin -c "DROP DATABASE IF EXISTS \"$new\" WITH (FORCE)" -c "DROP DATABASE IF EXISTS \"$old\" WITH (FORCE)" \
    -c "CREATE DATABASE \"$new\" TEMPLATE template0"
pg_restore -U "$POSTGRES_USER" --no-owner --no-privileges --single-transaction --exit-on-error -d "$new"
tables=$(psql -X -At -U "$POSTGRES_USER" -d "$new" -c \
    "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tablename IN ('raw_news', 'entities', 'predictions')")
[ "$tables" = 3 ] || { echo "the dump lacks tables of TradeMeUp" >&2; exit 1; }

rename=""
if [ "$(admin -c "SELECT count(*) FROM pg_database WHERE datname = '$db'")" != 0 ]; then
    rename="ALTER DATABASE \"$db\" RENAME TO \"$old\";"
fi
# The health check connects every few seconds and can get in the way
for _ in 1 2 3 4 5; do
    admin -o /dev/null -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$db'"
    if admin -c "BEGIN; $rename ALTER DATABASE \"$new\" RENAME TO \"$db\"; COMMIT;"; then
        admin -c "DROP DATABASE IF EXISTS \"$old\" WITH (FORCE)"
        exit 0
    fi
    sleep 1
done
exit 1
