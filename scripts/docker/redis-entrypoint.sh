#!/bin/sh
set -eu

if [ "${1:-}" = healthcheck ]; then
    if [ -n "${REDIS_PASSWORD:-}" ]; then
        export REDISCLI_AUTH="$REDIS_PASSWORD"
    fi
    test "$(redis-cli --raw ping)" = PONG
    exit
fi

if [ "${1:-}" = redis-server ]; then
    auth_rule=nopass
    if [ -n "${REDIS_PASSWORD:-}" ]; then
        # Redis accepts a password verifier as an ACL rule. Keep the password out of argv.
        digest=$(printf '%s' "$REDIS_PASSWORD" | sha256sum)
        auth_rule="#${digest%% *}"
    fi
    set -- "$@" --user default reset on "$auth_rule" '~*' \
        '+ping' '+hello' '+select' '+client|setinfo' '+get' '+setex' '+scan' \
        '+unlink' '+flushdb' '+info' '+dbsize'
    unset REDIS_PASSWORD
fi

exec docker-entrypoint.sh "$@"
