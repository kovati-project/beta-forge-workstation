#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Validate Phase 06: Loadout Manager
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/loadout-state.sh"  # container_running, output_has (no `docker ... | grep -q` under pipefail)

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

echo "=== Phase 06 Validation ==="
echo ""

# Service
check "Loadout Manager container running" "container_running loadout-manager"
check "API responding at :8800" "curl -sf http://localhost:8800/health"

# Endpoints
check "GET /loadouts lists all profiles" "curl -sf http://localhost:8800/loadouts | jq -e 'length > 1' > /dev/null"
check "GET /status returns GPU info" "curl -sf http://localhost:8800/status | jq -e '.gpus[0]' > /dev/null"
# the root element is in the built UI only, not in the "not built yet" fallback page
check "Web UI loads" "output_has 'id=\"root\"' curl -sf http://localhost:8800/"

# Profiles validation
echo ""
check "At least 8 profiles defined" "curl -sf http://localhost:8800/loadouts | jq -e 'length >= 8' > /dev/null"
check "inference-4gpu profile exists" "curl -sf http://localhost:8800/loadouts | jq -e '.\"inference-4gpu\"' > /dev/null"
check "training-lora-text profile exists" "curl -sf http://localhost:8800/loadouts | jq -e '.\"training-lora-text\"' > /dev/null"

# Docker socket access
echo ""
check "Docker socket accessible" "docker ps --filter name=vllm-4gpu > /dev/null"

echo ""
echo "Result: ${PASS} passed, ${FAIL} failed"
[[ $FAIL -eq 0 ]] && echo -e "${GREEN}Phase 06 READY${NC}" || echo -e "${RED}Phase 06 NOT READY${NC}"
exit $FAIL
