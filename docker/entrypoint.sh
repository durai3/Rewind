#!/bin/sh
# Profiles pin base_compute_layer.base_url to localhost, which inside a container is
# the container itself. When OLLAMA_BASE_URL is set, point the image's copy of every
# profile at it (e.g. the compose `ollama` service). Host files are never touched.
set -eu

if [ -n "${OLLAMA_BASE_URL:-}" ]; then
    for profile in /app/configs/*.json; do
        [ -e "$profile" ] || continue
        sed -i "s|\"base_url\"[[:space:]]*:[[:space:]]*\"[^\"]*\"|\"base_url\": \"${OLLAMA_BASE_URL}\"|" "$profile"
    done
fi

exec "$@"
