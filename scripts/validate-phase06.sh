#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Validate Phase 06: Loadout Manager
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase06.sh [-h|--help]

Checks Phase 06: the loadout manager, its API, UI, profiles and Docker access.
Changes nothing. Exit status: the number of failed checks.

Docker is asked first. When it cannot be asked (not allowed, not running, not
installed), that is a failed check with Docker's reason, what needs Docker is "not
checked", and the other checks still run. A Docker that does not answer within
DOCKER_CALL_TIMEOUT seconds (default 30) ends the run with exit status 1.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

source "$(dirname "${BASH_SOURCE[0]}")/lib/loadout-state.sh"  # container_running, output_has (no `docker ... | grep -q` under pipefail)
source "$(dirname "${BASH_SOURCE[0]}")/lib/validate-docker.sh"  # time limit, Ctrl-C, docker_ask

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
PASS=0; FAIL=0

check() {
    local desc="$1"; shift
    if eval "$@" &>/dev/null; then
        echo -e "${GREEN}✓${NC} $desc"
        PASS=$((PASS + 1))
    else
        echo -e "${RED}✗${NC} $desc"
        FAIL=$((FAIL + 1))
    fi
}

PROFILES_FILE="$(dirname "${BASH_SOURCE[0]}")/../loadout-manager/profiles.yaml"

# Is every profile this checkout ships in GET /loadouts? Custom ones may come on top.
# On failure PROFILES_DIFF says why (check() discards the output).
PROFILES_DIFF=""
shipped_profiles_listed() {
    local shipped listed name missing="" extra=""
    # the two-space keys under `profiles:`
    PROFILES_DIFF="no profiles could be read from $PROFILES_FILE"
    shipped=$(awk '/^[^[:space:]#]/ { inp = /^profiles:/ }
        inp && /^  [A-Za-z0-9_-]+:[[:space:]]*(#.*)?$/ { sub(/:.*/, ""); print $1 }' "$PROFILES_FILE") || return 1
    [[ -n "$shipped" ]] || return 1
    PROFILES_DIFF="the profile list could not be read from GET /loadouts"
    listed=$(curl -sf --max-time 10 http://localhost:8800/loadouts | jq -r 'keys[]') || return 1
    for name in $shipped; do
        grep -Fxq -- "$name" <<< "$listed" || missing+=" $name"
    done
    [[ -n "$missing" ]] || return 0
    for name in $listed; do
        grep -Fxq -- "$name" <<< "$shipped" || extra+=" $name"
    done
    PROFILES_DIFF="missing from GET /loadouts:$missing"
    if [[ -n "$extra" ]]; then
        PROFILES_DIFF+=$'\n'"    listed but not in profiles.yaml (custom, or another checkout):$extra"
    fi
    return 1
}

echo "=== Phase 06 Validation ==="
echo ""

docker_ask || check "$DOCKER_WHY" false

# Service
docker_check "Loadout Manager container running" "container_running loadout-manager"
check "API responding at :8800" "curl -sf --max-time 10 http://localhost:8800/health"

# Endpoints
check "GET /loadouts lists all profiles" "curl -sf --max-time 10 http://localhost:8800/loadouts | jq -e 'length > 1' > /dev/null"
check "GET /status returns GPU info" "curl -sf --max-time 10 http://localhost:8800/status | jq -e '.gpus[0]' > /dev/null"
# the root element is in the built UI only, not in the "not built yet" fallback page
check "Web UI loads" "output_has 'id=\"root\"' curl -sf --max-time 10 http://localhost:8800/"

# Profiles validation
echo ""
FAIL_BEFORE=$FAIL
check "Every profile in profiles.yaml is listed" "shipped_profiles_listed"
if (( FAIL > FAIL_BEFORE )); then
    printf '    %s\n' "$PROFILES_DIFF"
fi
check "inference-4gpu profile exists" "curl -sf --max-time 10 http://localhost:8800/loadouts | jq -e '.\"inference-4gpu\"' > /dev/null"
check "training-lora-text profile exists" "curl -sf --max-time 10 http://localhost:8800/loadouts | jq -e '.\"training-lora-text\"' > /dev/null"

# Docker socket access
echo ""
docker_check "Docker socket accessible" "docker ps --filter name=vllm-4gpu > /dev/null"

echo ""
echo "Result: ${PASS} passed, ${FAIL} failed"
[[ $FAIL -eq 0 ]] && echo -e "${GREEN}Phase 06 READY${NC}" || echo -e "${RED}Phase 06 NOT READY${NC}"
exit $FAIL
