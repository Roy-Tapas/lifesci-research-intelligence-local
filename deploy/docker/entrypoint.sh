#!/bin/sh
# Shared entrypoint for every service image.
#  1. PORT: the service reads <SVC>_PORT; map the platform's PORT onto it.
#  2. DB_HOST: .env points at localhost for local runs; inside compose the database is "db".
#     Only the host of the two database URLs is rewritten. Values are never printed.
set -eu

if [ -n "${PORT_VAR:-}" ]; then
    export "${PORT_VAR}=${PORT:-}"
fi

if [ -n "${DB_HOST:-}" ]; then
    for name in DATABASE_URL MCP_DATABASE_URL; do
        value=$(printenv "$name" || true)
        if [ -n "$value" ]; then
            value=$(printf '%s' "$value" | sed -E "s#@(localhost|127\.0\.0\.1|host\.docker\.internal)([:/])#@${DB_HOST}\2#")
            export "$name=$value"
        fi
    done
fi

exec "$@"
