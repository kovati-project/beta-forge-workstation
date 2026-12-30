#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Run on the workstation after deploy-phase03.sh and model downloads complete.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/validate-phase03.sh [-h|--help]

Checks Phase 03, text inference: vllm-4gpu, vllm-embed, that no ollama
container is left, pair A when it runs or the active loadout has it, and the
model directories. Changes nothing.
vllm-4gpu and vllm-embed are checked when the active loadout has them; also when
the Loadout Manager does not say what should run. Then vllm-4gpu, when it is not
running, is left out while another vllm-* chat server runs, and vllm-embed, when
neither it nor vllm-4gpu is running, while vllm-pair-b runs (no room for it on
GPU 1). The loadout's other vllm-*
services must have a healthy container; when the manager does not say what should
run, every other chat server that does run. During a loadout switch the check
fails: run it again.
Exit status: the number of failed checks.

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

source "$(dirname "${BASH_SOURCE[0]}")/lib/loadout-state.sh"  # container_running, container_exists, output_has (no `docker ... | grep -q` under pipefail)
# shellcheck source=lib/wait-helpers.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/wait-helpers.sh"  # wait_for_healthy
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

# The host GPUs Docker reserves for a container (compose's device_ids), such as "0,3".
# Not its CUDA_VISIBLE_DEVICES: Docker renumbers the GPUs inside, so compose leaves that out.
reserved_gpus() {
    docker inspect --type container \
        -f '{{range .HostConfig.DeviceRequests}}{{join .DeviceIDs ","}}{{end}}' "$1"
}

echo "=== Phase 03 Validation ==="
echo ""

docker_ask || check "$DOCKER_WHY" false
need_tools curl || check "$TOOLS_WHY" false

LOADOUT_RC=0
loadout_read_scope || LOADOUT_RC=$?
# Is <service> to be checked? Also when no loadout says what should run.
wanted() { (( LOADOUT_RC == 1 )) || loadout_expects "$1"; }
skip() { echo -e "${YELLOW}—${NC} $1"; }

# Default stack: vllm-4gpu (Qwen3.8-27B) + vllm-embed. vllm-4gpu needs all four GPUs,
# so it cannot run beside another vLLM chat server.
if (( LOADOUT_RC == 2 )); then
    check "vLLM not checked: a loadout switch is in progress, run this again" false
else
    (( LOADOUT_RC == 0 )) || skip "$LOADOUT_WHY: checking the default stack"
    # Nothing says what should run: the other chat servers that do run.
    OTHER_CHAT=""
    if (( LOADOUT_RC == 1 && DOCKER_ANSWERS )); then
        # `|| true`: none is no error. Without an answer from docker there is none
        # either, and the checks below fail.
        OTHER_CHAT=$(docker ps --format '{{.Names}}' 2>/dev/null \
            | grep '^vllm-' | grep -vx -e vllm-4gpu -e vllm-embed) || true
    fi
    if ! wanted vllm-4gpu; then
        skip "vllm-4gpu not checked: not expected by the active loadout '$LOADOUT_PROFILE'"
    elif [[ -n "$OTHER_CHAT" ]] && ! container_running vllm-4gpu; then
        skip "vllm-4gpu not checked: ${OTHER_CHAT%%$'\n'*} is using its GPUs"
    else
        docker_check "vllm-4gpu container running"      "container_running vllm-4gpu"
        http_check "vllm-4gpu serving qwen3.8-27b"    "curl -sf --max-time 10 http://localhost:8002/v1/models | grep -q '\"qwen3.8-27b\"'"
    fi
    # One that is broken is not fine for being unlisted (restarting, loading: unhealthy).
    for service in $OTHER_CHAT; do loadout_check_vllm_health "$service"; done
    # Pair B takes 0.92 of GPU 1 and vllm-embed, on that GPU, asks for 0.08: there is
    # no room for both. (inference-4gpu-large leaves vllm-embed out by choice, and
    # its containers look like those of inference-4gpu: still checked.)
    if ! wanted vllm-embed; then
        skip "vllm-embed not checked: not expected by the active loadout '$LOADOUT_PROFILE'"
    elif (( LOADOUT_RC == 1 && DOCKER_ANSWERS )) && container_running vllm-pair-b \
            && ! container_running vllm-embed && ! container_running vllm-4gpu; then
        skip "vllm-embed not checked: vllm-pair-b leaves no room for it on GPU 1"
    else
        docker_check "vllm-embed container running"     "container_running vllm-embed"
        http_check "vllm-embed serving nomic-embed-text" "curl -sf --max-time 10 http://localhost:8003/v1/models | grep -q nomic-embed-text"
    fi
    (( LOADOUT_RC != 0 )) || loadout_check_other_vllm vllm-4gpu vllm-embed vllm-pair-a
fi
# docker must answer first: a missing docker or a stopped daemon is not "removed".
# container_exists: a leftover ollama image or volume is not a container.
docker_check "Ollama container removed"         "docker ps -aq >/dev/null && ! container_exists ollama"

# vLLM pair A (opt-in loadout profile; shares GPUs with the default stack)
echo ""
if (( LOADOUT_RC != 2 )) && { { (( DOCKER_ANSWERS )) && container_running vllm-pair-a; } || { (( LOADOUT_RC == 0 )) && loadout_expects vllm-pair-a; }; }; then
    docker_check "vLLM pair A container running"  "container_running vllm-pair-a"
    http_check "vLLM pair A API responding"     "curl -sf --max-time 10 http://localhost:8000/v1/models"
    docker_check "vLLM pair A using GPU 0+3"      "output_has '^0,3\$' reserved_gpus vllm-pair-a"
    warn "First-token latency <2s for 32B — test: curl -s http://localhost:8000/v1/chat/completions -H 'Content-Type: application/json' -d '{\"model\":\"current-model\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}],\"max_tokens\":5}'"
    warn "GPU0+GPU3 VRAM consumed — check: nvidia-smi"
    warn "No NCCL errors — check: docker logs vllm-pair-a 2>&1 | grep -i nccl"
    warn "GPU utilization >80% during inference — check: nvidia-smi dmon -s u -d 2"
elif (( LOADOUT_RC != 2 && ! DOCKER_ANSWERS )); then
    skip "vLLM pair A not checked: cannot query docker (opt-in profile: inference-pair-a)"
elif (( LOADOUT_RC != 2 )); then
    skip "vLLM pair A not running (opt-in profile: inference-pair-a)"
fi

# Storage
echo ""
check "/data/models/vllm exists"         "test -d /data/models/vllm"
check "/data/models/hf-cache exists"     "test -d /data/models/hf-cache"

echo ""
echo "Result: ${PASS} passed, ${FAIL} failed, ${WARN} manual checks"
[[ $FAIL -eq 0 ]] && echo -e "${GREEN}Phase 03 READY${NC}" || echo -e "${RED}Phase 03 NOT READY — fix failures above${NC}"
exit $FAIL
