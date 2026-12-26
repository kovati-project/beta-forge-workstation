#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 03: Text Inference Stack
# Run on the workstation as kasemo.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase03.sh [-h|--help]

Deploys Phase 03, text inference: starts vllm-4gpu (Qwen3.8-27B) and vllm-embed
when they are not running and waits for both to answer. Before that it runs
setup-storage.sh if the model directories are missing, downloads the model
(about 31 GB) if it is missing, points /data/models/vllm/large at it and removes
stopped ollama and vllm-pair-a/b containers. It stops while another GPU loadout
is active.

Environment:
  PHASE03_MODEL_TIMEOUT  seconds to wait for vllm-4gpu (default 900)
  PHASE03_EMBED_TIMEOUT  seconds to wait for vllm-embed (default 300)
  LOADOUT_API            loadout manager address (default http://localhost:8800)
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"
# shellcheck source=lib/env-file.sh
source "$REPO_ROOT/scripts/lib/env-file.sh"      # env_file_complete

echo "=== Phase 03: Text Inference Deploy ==="
echo ""

# Nothing is applied from a docker/.env that a failed write may have cut short.
env_file_complete "$REPO_ROOT/docker/.env" || exit 1

# ── Verify compose file exists ────────────────────────────────────────────────
if [[ ! -f "$REPO_ROOT/docker/compose.inference.yml" ]]; then
    echo "ERROR: Expected compose file at $REPO_ROOT/docker/compose.inference.yml"
    exit 1
fi

# ── 0. Refuse to start 4gpu on top of another GPU loadout (#123) ──────────────
# vllm-4gpu takes all four GPUs. If a different loadout is serving (Huihui,
# pair A/B, training, studio), starting it would evict or OOM that
# loadout, and `restart: unless-stopped` turns that into a crash loop. Switch
# loadouts through the manager instead (it stops the old one first):
#   curl -X POST http://localhost:8800/activate/inference-4gpu
OTHER_GPU_CONTAINERS="vllm-pair-a vllm-pair-b vllm-huihui vllm-huihui-coder vllm-huihui-fp8 vllm-huihui-coder-fp8 kohya axolotl unsloth comfyui invokeai"
busy=""
for c in $OTHER_GPU_CONTAINERS; do
    container_running "$c" && busy="$busy $c"
done
loadout_read_state || true
case "$LOADOUT_ACTIVE_PROFILE" in
    ""|idle|inference-4gpu) ;;
    *) busy="$busy (loadout $LOADOUT_ACTIVE_PROFILE)" ;;
esac
if [[ -n "$busy" ]]; then
    echo "ERROR: another GPU loadout is active:$busy"
    echo "  Not starting vllm-4gpu over it. To switch, use the loadout manager:"
    echo "    curl -X POST ${LOADOUT_API}/activate/inference-4gpu"
    exit 1
fi

# ── 1. Storage ────────────────────────────────────────────────────────────────
echo "[1/4] Verifying storage layout..."
for dir in /data/models/vllm /data/models/hf-cache; do
    if [[ ! -d "$dir" ]]; then
        echo "  Running setup-storage.sh..."
        bash "$REPO_ROOT/scripts/setup-storage.sh"
        break
    fi
done
echo "  ✓ Storage directories present"

# ── 2. Default model (Qwen3.8-27B-FP8 on all four GPUs) ───────────────────────
# vllm-4gpu serves /models/large. The loadout manager UI (Models → download,
# then activate slot "4gpu") does the same as the commands below.
MODEL_DIR=/data/models/vllm/qwen3.8-27b-fp8
echo "[2/4] Checking the default model..."
if [[ ! -f "$MODEL_DIR/config.json" ]]; then
    echo "  Downloading Qwen/Qwen3.8-27B-FP8 (~31 GB) to $MODEL_DIR..."
    # shellcheck source=lib/hf-hub.sh
    source "$REPO_ROOT/scripts/lib/hf-hub.sh"   # no pip3 into the system Python (PEP 668, #291)
    ensure_hf_hub || exit 1
    huggingface-cli download Qwen/Qwen3.8-27B-FP8 --local-dir "$MODEL_DIR" --exclude '*.gguf'
fi
if [[ "$(readlink /data/models/vllm/large)" != "qwen3.8-27b-fp8" ]]; then
    # relative target: it must resolve inside the container too (/models/large)
    ln -sfn qwen3.8-27b-fp8 /data/models/vllm/large
fi
echo "  ✓ /data/models/vllm/large -> $(readlink /data/models/vllm/large)"

# ── 3. Remove stale containers that would hold VRAM ───────────────────────────
# Only containers that are NOT running (step 0 already refused if any other GPU
# loadout is up): the retired Ollama container and leftover pair A/B shells.
echo "[3/4] Removing stopped GPU containers..."
for c in ollama vllm-pair-a vllm-pair-b; do
    if docker inspect "$c" &>/dev/null; then
        if container_running "$c"; then
            echo "ERROR: $c is running; refusing to remove it" >&2
            exit 1
        fi
        docker rm -f "$c" > /dev/null && echo "  removed $c"
    fi
done

# ── 4. Default stack ──────────────────────────────────────────────────────────
# Start only what is not already running, by name (both are behind compose
# profiles, so naming them is what enables them). A running vllm-4gpu or
# vllm-embed is never recreated, and there is no --remove-orphans: it would
# remove containers of other profiles in this project (Huihui, pair A/B).
echo "[4/4] Starting vllm-4gpu (Qwen3.8-27B) and vllm-embed..."
to_start=()
for c in vllm-4gpu vllm-embed; do
    if container_running "$c"; then
        echo "  $c is already running; leaving it as is"
        # Never recreate it here (a restart reloads the model: minutes of
        # downtime), but do not stay silent when it no longer matches the repo.
        if compose_config_drifted "$c" "$REPO_ROOT/docker/compose.inference.yml" "$c"; then
            echo "  WARNING: $c was created from an older compose config than the one in this repo" >&2
            echo "           (service definition or .env changed) and is still running that old config." >&2
            echo "           To apply it at a quiet moment (recreates it and reloads the model):" >&2
            echo "             docker compose -f docker/compose.inference.yml up -d $c" >&2
        fi
    else
        remove_orphan "$c" ai-inference
        to_start+=("$c")
    fi
done
ensure_workstation_network
if [[ ${#to_start[@]} -gt 0 ]]; then
    docker compose -f "$REPO_ROOT/docker/compose.inference.yml" up -d "${to_start[@]}"
fi
# Fail the deploy when a model never loads (#134): a "complete" Phase 03 with
# nothing serving made Phase 05 and every later phase fail in confusing ways.
# Timeouts (seconds) can be shortened, e.g. PHASE03_MODEL_TIMEOUT=60 on a retry.
MODEL_TIMEOUT="${PHASE03_MODEL_TIMEOUT:-900}"
EMBED_TIMEOUT="${PHASE03_EMBED_TIMEOUT:-300}"
# wait_for_models <port> <seconds> <interval>: 0 once /v1/models answers.
wait_for_models() {
    local port="$1" limit="$2" step="$3" waited=0
    until curl -sf --max-time 5 "http://localhost:$port/v1/models" &>/dev/null; do
        (( waited >= limit )) && return 1
        sleep "$step"
        waited=$(( waited + step ))
    done
}
echo "  Waiting for model load (first start also compiles CUDA graphs; 3–10 min)..."
LOAD_FAILED=0
if wait_for_models 8002 "$MODEL_TIMEOUT" 10; then
    echo "  ✓ vllm-4gpu ready on :8002"
else
    echo "  ✗ vllm-4gpu is not serving after ${MODEL_TIMEOUT}s. Check: docker logs -f vllm-4gpu" >&2
    LOAD_FAILED=1
fi
if wait_for_models 8003 "$EMBED_TIMEOUT" 5; then
    echo "  ✓ vllm-embed ready on :8003"
else
    echo "  ✗ vllm-embed is not serving after ${EMBED_TIMEOUT}s. Check: docker logs -f vllm-embed" >&2
    LOAD_FAILED=1
fi
if (( LOAD_FAILED )); then
    echo "" >&2
    echo "=== Phase 03 FAILED: a model did not load (the containers are left running) ===" >&2
    exit 1
fi

echo ""
echo "=== Deploy complete ==="
echo ""
echo "Optional models for the pair A/B profiles (each stops the default stack):"
echo ""
echo "  vLLM 32B model (pair A):"
# A private venv (lib/hf-hub.sh): pip3 into the system Python fails on PEP 668 hosts (#291).
echo "    source \"$REPO_ROOT/scripts/lib/hf-hub.sh\" && ensure_hf_hub"
echo "    huggingface-cli download Qwen/Qwen2.5-32B-Instruct \\"
echo "      --local-dir /data/models/vllm/qwen2.5-32b --exclude '*.gguf'"
echo "    ln -sfn qwen2.5-32b /data/models/vllm/current"
echo "    curl -X POST http://localhost:8800/activate/inference-pair-a"
