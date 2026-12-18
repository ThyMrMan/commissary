#!/bin/sh
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
    if [ "$(id -g commissary)" != "$PGID" ]; then
        groupmod -o -g "$PGID" commissary
    fi
    if [ "$(id -u commissary)" != "$PUID" ]; then
        usermod -o -u "$PUID" commissary
    fi
    chown -R commissary:commissary /config /data
    exec gosu commissary "$@"
fi

exec "$@"
