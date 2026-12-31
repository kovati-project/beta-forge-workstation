#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Validate Phase 06: Loadout Manager
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase06.sh [-h|--help]

Checks Phase 06: the loadout manager, its API, UI, profiles and Docker access.
Changes nothing. Exit status: the number of failed checks.

Environment:
  LOADOUT_API_KEY  key for the manager, when it wants one (default: docker/.env)

Docker is asked first. When it cannot be asked (not allowed, not running, not
installed), that is a failed check with Docker's reason, what needs Docker is "not
checked", and the other checks still run. A Docker that does not answer within
DOCKER_CALL_TIMEOUT seconds (default 30) ends the run with exit status 1.
A tool that is not installed is a failed check too, and what needs it is "not
checked".
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"
REPO_ROOT="$(CDPATH="" cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # loadout_load_api_key reads docker/.env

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
    listed=$(_loadout_curl 10 -sf http://localhost:8800/loadouts | jq -r 'keys[]') || return 1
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
need_tools curl jq || check "$TOOLS_WHY" false

# The manager asks for a key in appliance mode and with LOADOUT_REQUIRE_AUTH. What it
# refuses for want of one (401, 403), or while it cannot check access (503), is not
# looked at, which is no missing profile. A route has 503s of its own (/loadouts with
# an unreadable profiles.yaml): the access check's are known by their text
# (api/access.py), and any other is that route's failure.
ACCESS_503='Access settings are unavailable|API keys cannot be checked'
loadout_load_api_key
declare -A REFUSED=()
REFUSED_CODE=""
if ! tool_missing curl; then
    for path in /status /loadouts /; do
        # the body and the status of one request: a second one may be answered otherwise
        answer=$(_loadout_curl 10 -s -w '\n%{http_code}' "http://localhost:8800$path" 2>/dev/null) || true
        code=${answer##*$'\n'}
        [[ "$code" != 000 ]] || break   # no answer: the checks say so, do not wait three times
        [[ "$code" == 401 || "$code" == 403 || ( "$code" == 503 && "$answer" =~ $ACCESS_503 ) ]] || continue
        REFUSED[$path]=$code; REFUSED_CODE=$code
    done
fi
# api_check <path> <tools> <description> <command>...: tool_check for a request to <path>.
api_check() {
    local path=$1
    shift
    if [[ -n "${REFUSED[$path]:-}" ]]; then
        check "$2: not checked, the Loadout Manager refuses the request (HTTP ${REFUSED[$path]})" false
    else
        tool_check "$@"
    fi
}
if [[ "$REFUSED_CODE" == 503 ]]; then
    echo "-  The Loadout Manager cannot check access right now (HTTP 503)."
    echo "   Next: see what it cannot read with: docker logs loadout-manager (docs/security-api-access.md)"
elif [[ -n "$REFUSED_CODE" ]]; then
    if [[ -n "${LOADOUT_API_KEY:-}" ]]; then
        why="it does not accept the LOADOUT_API_KEY of the environment or docker/.env"
    elif [[ -f "$REPO_ROOT/docker/.env" && ! -r "$REPO_ROOT/docker/.env" ]]; then
        why="docker/.env is not readable by $(id -un), so no key was sent"
    else
        why="there is no LOADOUT_API_KEY in the environment or docker/.env"
    fi
    echo "-  The Loadout Manager wants an API key (HTTP $REFUSED_CODE): $why."
    echo "   Next: set LOADOUT_API_KEY in docker/.env to a key of the manager (docs/security-api-access.md)"
fi

# Service
docker_check "Loadout Manager container running" "container_running loadout-manager"
answer_check "API responding at :8800" http://localhost:8800/health '"status": ?"ok"'

# Endpoints
api_check /loadouts "curl jq" "GET /loadouts lists all profiles" "_loadout_curl 10 -sf http://localhost:8800/loadouts | jq -es '.[0] | length > 1' > /dev/null"
api_check /status "curl jq" "GET /status returns GPU info" "_loadout_curl 10 -sf http://localhost:8800/status | jq -es '.[0].gpus[0]' > /dev/null"
# the root element is in the built UI only, not in the "not built yet" fallback page
api_check / "curl" "Web UI loads" "output_has 'id=\"root\"' _loadout_curl 10 -sf http://localhost:8800/"

# Profiles validation
echo ""
FAIL_BEFORE=$FAIL
api_check /loadouts "curl jq" "Every profile in profiles.yaml is listed" "shipped_profiles_listed"
if (( FAIL > FAIL_BEFORE )) && [[ -n "$PROFILES_DIFF" ]]; then
    printf '    %s\n' "$PROFILES_DIFF"
fi
api_check /loadouts "curl jq" "inference-4gpu profile exists" "_loadout_curl 10 -sf http://localhost:8800/loadouts | jq -es '.[0].\"inference-4gpu\"' > /dev/null"
api_check /loadouts "curl jq" "training-lora-text profile exists" "_loadout_curl 10 -sf http://localhost:8800/loadouts | jq -es '.[0].\"training-lora-text\"' > /dev/null"

# Docker socket access
echo ""
docker_check "Docker socket accessible" "docker ps --filter name=vllm-4gpu > /dev/null"

echo ""
echo "Result: ${PASS} passed, ${FAIL} failed"
[[ $FAIL -eq 0 ]] && echo -e "${GREEN}Phase 06 READY${NC}" || echo -e "${RED}Phase 06 NOT READY${NC}"
exit $FAIL
