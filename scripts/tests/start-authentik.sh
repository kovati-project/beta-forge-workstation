#!/usr/bin/env bash
# CI only: start the Authentik of docker/compose.auth.yml (server, worker,
# PostgreSQL, Redis) as on a fresh host, with throwaway secrets, and wait until it
# answers. It writes docker/.env and /data/authentik, so it refuses to run outside
# GitHub Actions or where a docker/.env exists. For jobs that check something on a
# real Authentik (.github/workflows/authentik.yml).
#
# Usage: bash scripts/tests/start-authentik.sh
#   then: API on http://127.0.0.1:9080, `docker exec authentik-worker ak ...`

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

if [[ "${GITHUB_ACTIONS:-}" != true ]]; then
    echo "ERROR: only for a GitHub Actions runner: it writes docker/.env and /data/authentik" >&2
    exit 1
fi
if [[ -e "$ROOT/docker/.env" ]]; then
    echo "ERROR: $ROOT/docker/.env exists; not overwriting it" >&2
    exit 1
fi

(umask 077
for key in AUTHENTIK_PG_PASSWORD AUTHENTIK_REDIS_PASSWORD AUTHENTIK_SECRET_KEY; do
    printf '%s=%s\n' "$key" "$(openssl rand -hex 32)"
done > "$ROOT/docker/.env")

# The directories deploy-phase13.sh makes; the server and worker run as uid 1000.
sudo mkdir -p /data/authentik/{postgres,redis,media,custom-templates}
sudo chown 1000:1000 /data/authentik/media /data/authentik/custom-templates

timeout 900 docker compose -f "$ROOT/docker/compose.auth.yml" up -d --wait --wait-timeout 600
# the first start runs the database migrations
timeout 600 bash -c 'until curl -fsS -m 10 -o /dev/null http://127.0.0.1:9080/-/health/ready/; do sleep 5; done'
echo "Authentik is ready"
