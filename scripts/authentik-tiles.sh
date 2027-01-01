#!/bin/bash
# Make the tiles on Authentik's "My applications" page match this host (#1149).
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/authentik-tiles.sh

Applies the tiles of configs/authentik/blueprints/kovati-tiles.yaml, hides the
tiles of the apps in DISABLED_SERVICES (docker/.env) and shows those of apps that
were taken out of it. Run it after changing that line; deploy-phase13.sh runs it
too. Nothing is deleted, and running it again changes nothing.

  AUTHENTIK_TILES_TIMEOUT   seconds for the call into authentik-worker (default 300)
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # DISABLED_SERVICES_LIST (#385)
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"        # wait_seconds

# An env file that cannot be read, or that a failed write cut short, would show
# every tile again.
ENV_FILE="$REPO_ROOT/docker/.env"
if [[ -e "$ENV_FILE" && ! -r "$ENV_FILE" ]]; then
    echo "ERROR: $ENV_FILE cannot be read" >&2
    exit 1
fi
env_file_complete "$ENV_FILE" || exit 1

LIMIT=$(wait_seconds "${AUTHENTIK_TILES_TIMEOUT:-300}" 300 AUTHENTIK_TILES_TIMEOUT)
code="$(cat "$REPO_ROOT/configs/authentik/tiles.py")
main(__import__('os').environ['KOVATI_DISABLED'].split())"

# `ak` logs JSON lines; only the script's own lines are shown, all of it on failure.
if out=$(timeout -k 5 "$LIMIT" docker exec -e KOVATI_DISABLED="$DISABLED_SERVICES_LIST" \
        authentik-worker ak shell -c "$code" 2>&1); then
    grep '^tiles:' <<<"$out" || { tail -n 20 <<<"$out"; echo "ERROR: no answer from the tiles script" >&2; exit 1; }
else
    tail -n 20 <<<"$out" >&2
    echo "ERROR: the Authentik tiles were not updated. Is authentik-worker running (docker ps)?" >&2
    exit 1
fi
