#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Validate Phase 05: Open WebUI + SearXNG
# Run on the workstation after deploy-phase05.sh completes.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase05.sh [-h|--help]

Checks Phase 05: Open WebUI, SearXNG, the model backends, ComfyUI and the
settings. ComfyUI is checked while it runs, and fails when the active loadout has
it and it is not running.
vllm-4gpu and vllm-embed are checked when the active loadout has them, and also
when the Loadout Manager does not say what should run. The loadout's other vllm-*
services must have a healthy container. During a loadout switch the check fails:
run it again.
The test search of SearXNG needs internet access: a search for which the engines
give nothing is a warning.
Changes nothing. Exit status: the number of failed checks.

Environment:
  WORKSTATION_HOST  address named in the manual checks (default: docker/.env)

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

source "$(dirname "${BASH_SOURCE[0]}")/lib/loadout-state.sh"  # container_running, output_has (no `docker ... | grep -q` under pipefail)
# shellcheck source=lib/wait-helpers.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/wait-helpers.sh"  # wait_for_healthy
source "$(dirname "${BASH_SOURCE[0]}")/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
source "$(dirname "${BASH_SOURCE[0]}")/lib/validate-docker.sh"  # time limit, Ctrl-C, docker_ask

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
PASS=0; FAIL=0; WARN=0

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

warn() {
    echo -e "${YELLOW}?${NC} $1 — check manually"
    WARN=$((WARN + 1))
}

# 0 when a search finds something. SearXNG also answers 200 when the engines it asks
# give nothing: it then lists them as unresponsive_engines, and that is 2.
searxng_search() {
    local url='http://localhost:8080/search?q=test&format=json' body
    ANSWER_WHY=""
    body=$(curl -sf --max-time 30 --noproxy '*' "$url") || return 1
    if [[ ! "$body" =~ \"results\":[[:space:]]*\[ ]]; then
        ANSWER_WHY="$url does not answer with search results (an empty answer, or another program on :8080?)"
    elif [[ ! "$body" =~ \"results\":[[:space:]]*\[[[:space:]]*\] ]]; then
        return 0
    elif [[ "$body" =~ \"unresponsive_engines\":[[:space:]]*\[[[:space:]]*\[ ]]; then
        return 2
    else
        ANSWER_WHY="SearXNG runs and reports no failing search engine, but its search found nothing (check the engines in configs/searxng/settings.yml)"
    fi
    return 1
}

echo "=== Phase 05 Validation ==="
echo ""

docker_ask || check "$DOCKER_WHY" false
need_tools curl || check "$TOOLS_WHY" false

# Services
docker_check "Open WebUI container running"  "container_running open-webui"
# the page, and /api/config as lib/first-owner.sh reads it
ANSWER_WHY=""
http_check "Open WebUI HTTP responding"    "http_answer http://localhost:3000/ && http_answer http://localhost:3000/api/config '\"status\": ?true'"
[[ -z "$ANSWER_WHY" ]] || echo "   $ANSWER_WHY"
docker_check "SearXNG container running"     "container_running searxng"
ANSWER_WHY="" SEARCH_RC=0
tool_missing curl || searxng_search || SEARCH_RC=$?
if (( SEARCH_RC == 2 )); then
    warn "SearXNG answers, but its test search found nothing: the search engines did not answer or refused (rate limit, CAPTCHA, no internet; see: docker logs searxng)"
else
    http_check "SearXNG API responding"    "(( SEARCH_RC == 0 ))"
    [[ -z "$ANSWER_WHY" ]] || echo "   $ANSWER_WHY"
fi

# Backends reachable from Open WebUI's perspective
echo ""
LOADOUT_RC=0
loadout_read_scope || LOADOUT_RC=$?
# Is <service> to be checked? Also when no loadout says what should run.
wanted() { (( LOADOUT_RC == 1 )) || loadout_expects "$1"; }
VLLM4=0
if (( LOADOUT_RC == 2 )); then
    check "vLLM backends not checked: a loadout switch is in progress, run this again" false
else
    (( LOADOUT_RC == 0 )) || echo -e "${YELLOW}—${NC} $LOADOUT_WHY: checking the default backends"
    if wanted vllm-4gpu; then
        VLLM4=1
        answer_check "vllm-4gpu reachable at :8002"  http://localhost:8002/v1/models '"data": ?\['
    else
        warn "SKIP vllm-4gpu check: not expected by the active loadout '$LOADOUT_PROFILE'"
    fi
    if wanted vllm-embed; then
        http_check "vllm-embed has nomic-embed-text" "curl -sf --max-time 10 http://localhost:8003/v1/models | grep -q nomic-embed-text"
    else
        warn "SKIP vllm-embed check: not expected by the active loadout '$LOADOUT_PROFILE'"
    fi
    (( LOADOUT_RC != 0 )) || loadout_check_other_vllm vllm-4gpu vllm-embed
fi
# ComfyUI is a loadout member (image-studio), not part of the phase deploy
# (#406): missing only fails when the active loadout has it.
COMFYUI=0
(( ! DOCKER_ANSWERS )) || { container_running comfyui && COMFYUI=1; }
if (( COMFYUI )); then
    answer_check "ComfyUI reachable at :8188"    http://localhost:8188/system_stats
elif (( ! DOCKER_ANSWERS && LOADOUT_RC == 0 )) && loadout_expects comfyui; then
    answer_check "ComfyUI reachable at :8188"    http://localhost:8188/system_stats
elif (( ! DOCKER_ANSWERS )); then
    warn "SKIP ComfyUI checks: cannot query docker"
elif (( LOADOUT_RC == 0 )) && loadout_expects comfyui; then
    check "ComfyUI container running (the active loadout '$LOADOUT_PROFILE' has it)" false
elif (( LOADOUT_RC == 0 )); then
    warn "SKIP ComfyUI checks: not expected by the active loadout '$LOADOUT_PROFILE' and not running"
elif (( LOADOUT_RC == 2 )); then
    warn "SKIP ComfyUI checks: not running, and a loadout switch is in progress"
else
    warn "SKIP ComfyUI checks: ComfyUI is not running (activate the image-studio loadout, then run this again)"
fi

# Config
echo ""
# inspect prints each variable as "NAME=value": an empty value has the quote right after "="
docker_check "WEBUI_SECRET_KEY not default"       "docker inspect open-webui | grep 'WEBUI_SECRET_KEY=[^\"]' | grep -v 'change-this'"
docker_check "ENABLE_SIGNUP=false set"            "output_has 'ENABLE_SIGNUP=false' docker inspect open-webui"
# `! grep` alone succeeds on a missing file, on a directory (Docker makes one for
# a bind mount of a missing file, see init-secrets.sh) and on an empty file
SEARXNG_CFG="$(dirname "${BASH_SOURCE[0]}")/../configs/searxng/settings.yml"
check "SearXNG secret_key not placeholder" '[[ -f "$SEARXNG_CFG" && -s "$SEARXNG_CFG" && -r "$SEARXNG_CFG" ]] && ! grep -qE "change-this-to-a-random-32-char-string|@SEARXNG_SECRET_KEY@" "$SEARXNG_CFG"'

# Manual checks
echo ""
warn "Admin account created and signup disabled — verify in browser"
if (( VLLM4 )); then
    warn "qwen3.8-27b visible in model selector — check http://${WORKSTATION_HOST}:3000"
    warn "Chat response from qwen3.8-27b works end-to-end"
fi
if (( COMFYUI )); then
    warn "/image command produces output via ComfyUI (requires checkpoint downloaded)"
fi
warn "Web search returns results in chat"
warn "RAG document upload works — try uploading a PDF and querying it"

echo ""
echo "Result: ${PASS} passed, ${FAIL} failed, ${WARN} manual checks"
[[ $FAIL -eq 0 ]] && echo -e "${GREEN}Phase 05 READY${NC}" || echo -e "${RED}Phase 05 NOT READY — fix failures above${NC}"
exit $FAIL
