#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Validate Phase 04: Image Inference Stack
# Run on the workstation after deploy-phase04.sh and at least one model download.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase04.sh [-h|--help]

Checks Phase 04: rembg, ComfyUI (only while it runs) and the model directories.
Changes nothing. Exit status: the number of failed checks.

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
source "$(dirname "${BASH_SOURCE[0]}")/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/comfyui-manager.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/comfyui-manager.sh"   # manager_complete, as deploy-phase04.sh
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

# The device IDs compose reserved for ComfyUI must be GPU 0 and nothing else.
comfyui_on_gpu0() {
    local ids
    ids=$(docker inspect --format '{{range .HostConfig.DeviceRequests}}{{range .DeviceIDs}}{{println .}}{{end}}{{end}}' comfyui) || return 1
    [[ "$ids" == 0 ]]
}

echo "=== Phase 04 Validation ==="
echo ""

docker_ask || check "$DOCKER_WHY" false
need_tools curl || check "$TOOLS_WHY" false

# Core services. ComfyUI is a loadout member (image-studio), not part of the
# phase deploy (#406): it is checked only while it runs.
COMFYUI=0
(( ! DOCKER_ANSWERS )) || { container_running comfyui && COMFYUI=1; }
if (( ! DOCKER_ANSWERS )); then
    warn "ComfyUI not checked: cannot query docker"
elif (( COMFYUI )); then
    http_check "ComfyUI API responding"     "curl -sf --max-time 10 http://localhost:8188/system_stats"
else
    warn "ComfyUI is not running (activate the image-studio loadout, then run this again)"
fi
docker_check "Rembg container running"        "container_running rembg"
http_check "Rembg API responding"           "curl -sf --max-time 10 -o /dev/null http://localhost:8190/api"  # as compose's healthcheck
check "Upscale model present (ComfyUI)" "output_has '.' ls /data/models/comfyui/upscale_models/"

# Models
echo ""
check "At least one ComfyUI checkpoint exists"  "output_has '.' ls /data/models/comfyui/checkpoints/"

# ComfyUI Manager and GPU assignment
if (( COMFYUI )); then
    # pip in the container: four times the limit of a docker call
    check "ComfyUI Manager installed"  "docker_within 4 manager_complete"
    [[ -z "$DOCKER_SILENT" ]] || echo "   docker exec gave no answer in $DOCKER_SILENT s (check: docker logs --tail 50 comfyui)"
    echo ""
    check "ComfyUI assigned to GPU0"   "comfyui_on_gpu0"
fi

# InvokeAI should NOT be running
echo ""
if (( DOCKER_ANSWERS )); then
    check "InvokeAI NOT running (correct — profiled)" "! container_running invokeai"
else
    check "InvokeAI (profiled, should be off): not checked, cannot query docker" false
fi

# Manual checks
echo ""
warn "ComfyUI web UI loads at https://comfyui.ai.local (or http://localhost:8188 on this machine)"
warn "Checkpoint visible in ComfyUI model list (refresh browser)"
warn "Test generation completes — queue a simple txt2img and check /data/outputs/comfyui/"
warn "GPU0 VRAM shows 8–12GB during SDXL generation — check: nvidia-smi"

echo ""
echo "Result: ${PASS} passed, ${FAIL} failed, ${WARN} manual checks"
[[ $FAIL -eq 0 ]] && echo -e "${GREEN}Phase 04 READY${NC}" || echo -e "${RED}Phase 04 NOT READY — fix failures above${NC}"
exit $FAIL
