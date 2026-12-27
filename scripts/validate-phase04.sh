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
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

source "$(dirname "${BASH_SOURCE[0]}")/lib/loadout-state.sh"  # container_running, output_has (no `docker ... | grep -q` under pipefail)
source "$(dirname "${BASH_SOURCE[0]}")/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/comfyui-manager.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/comfyui-manager.sh"   # manager_complete, as deploy-phase04.sh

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

# Core services. ComfyUI is a loadout member (image-studio), not part of the
# phase deploy (#406): it is checked only while it runs.
COMFYUI=0
container_running comfyui && COMFYUI=1
if (( COMFYUI )); then
    check "ComfyUI API responding"     "curl -sf --max-time 10 http://localhost:8188/system_stats"
else
    warn "ComfyUI is not running (activate the image-studio loadout, then run this again)"
fi
check "Rembg container running"        "container_running rembg"
check "Rembg API responding"           "curl -sf --max-time 10 -o /dev/null http://localhost:8190/api"  # as compose's healthcheck
check "Upscale model present (ComfyUI)" "output_has '.' ls /data/models/comfyui/upscale_models/"

# Models
echo ""
check "At least one ComfyUI checkpoint exists"  "output_has '.' ls /data/models/comfyui/checkpoints/"

# ComfyUI Manager and GPU assignment
if (( COMFYUI )); then
    check "ComfyUI Manager installed"  "manager_complete"
    echo ""
    check "ComfyUI assigned to GPU0"   "comfyui_on_gpu0"
fi

# InvokeAI should NOT be running
echo ""
check "InvokeAI NOT running (correct — profiled)" "! container_running invokeai"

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
