#!/usr/bin/env sh
# Odyssey launcher for macOS and Linux. Requires Docker with the Compose plugin.
# The Windows equivalent is scripts/start.ps1.
set -eu

cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example. Edit AGENT_WORKSPACE_ROOT and the model settings, then run this script again."
    "${EDITOR:-vi}" .env
    exit 0
fi

docker compose up -d --build

echo "Waiting for http://localhost:6868 ..."
i=0
while [ "$i" -lt 60 ]; do
    if curl -fsS -m 2 http://127.0.0.1:6868/api/v1/health >/dev/null 2>&1; then
        if command -v open >/dev/null 2>&1; then
            open http://localhost:6868
        elif command -v xdg-open >/dev/null 2>&1; then
            xdg-open http://localhost:6868 >/dev/null 2>&1 || true
        fi
        exit 0
    fi
    i=$((i + 1))
    sleep 2
done

echo "Frontend did not become healthy. Check: docker compose logs --tail 100"
exit 1
