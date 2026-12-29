#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 03: Text Inference Stack
# Run on the workstation as kasemo.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase03.sh [-h|--help]

Deploys Phase 03, text inference: starts vllm-4gpu and vllm-embed
when they are not running and waits for both to answer. Before that it runs
setup-storage.sh if the model directories are missing and removes stopped ollama
and vllm-pair-a/b containers. It stops while another GPU loadout is active.

The model for vllm-4gpu is the one /data/models/vllm/large points to. If you have
set another model there, it is kept. Otherwise the script downloads the default,
Qwen3.8-27B-FP8 (about 31 GB), or the rest of it after a download that was cut
short, and points the link at it.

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
# shellcheck source=lib/phase-warnings.sh
source "$REPO_ROOT/scripts/lib/phase-warnings.sh"    # phase_warning
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"      # wait_seconds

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

# ── 2. The model vllm-4gpu serves ─────────────────────────────────────────────
# vllm-4gpu serves /models/large. The loadout manager UI (Models → download,
# then activate slot "4gpu") sets the same link, so a link to another model is the
# user's choice: it is kept, and the default model is then not downloaded.
VLLM_DIR=/data/models/vllm
DEFAULT_MODEL=qwen3.8-27b-fp8
MODEL_DIR="$VLLM_DIR/$DEFAULT_MODEL"
SLOT="$VLLM_DIR/large"

# model_problem <dir>: print why the model in <dir> cannot be loaded; nothing when it
# looks complete. config.json arrives early in a download, so it proves nothing about
# the weights: every weight file that the index names must be there. (huggingface-cli
# and the loadout manager give a file its real name only when it is complete.)
model_problem() {
    local dir=$1 index files f
    if [[ -d "$dir" && ! ( -r "$dir" && -x "$dir" ) ]]; then
        echo "$(id -un) may not read it"; return 0
    elif [[ -e "$dir/.downloading" ]]; then
        echo "its download in the loadout manager UI has not finished"; return 0
    elif [[ ! -f "$dir/config.json" && ! -f "$dir/params.json" ]]; then
        echo "it has no config.json"; return 0
    elif [[ -f "$dir/params.json" ]] && compgen -G "$dir/consolidated*.safetensors" > /dev/null; then
        return 0    # Mistral's own format, without an index
    fi
    for index in "$dir/model.safetensors.index.json" "$dir/pytorch_model.bin.index.json"; do
        [[ -f "$index" ]] || continue
        files=$(grep -oE '"[^"]*\.(safetensors|bin)"' "$index" | tr -d '"' | sort -u) || true
        [[ -n "$files" ]] || { echo "${index##*/} names no files"; return 0; }
        while IFS= read -r f; do
            [[ -s "$dir/$f" ]] || { echo "$f is missing"; return 0; }
        done <<< "$files"
        return 0
    done
    if compgen -G "$dir/*-of-*.safetensors" > /dev/null || compgen -G "$dir/*-of-*.bin" > /dev/null; then
        echo "it is in several parts, and the index that lists them is missing"
    elif ! compgen -G "$dir/*.safetensors" > /dev/null && ! compgen -G "$dir/pytorch_model*.bin" > /dev/null; then
        echo "it has no weight files"
    fi
}

# default_model_problem: the same for the default model, whose files are known. The
# index and the tokenizer come after most of the weights in its download.
default_model_problem() {
    local f
    for f in config.json model.safetensors.index.json tokenizer.json tokenizer_config.json \
        chat_template.jinja preprocessor_config.json video_preprocessor_config.json; do
        [[ -s "$MODEL_DIR/$f" ]] || { echo "$f is missing"; return 0; }
    done
    model_problem "$MODEL_DIR"
}

# slot_leaves_models: does the slot lead somewhere the vLLM container cannot follow? It
# has $VLLM_DIR only, as /models, so an absolute link or one out of the folder is a
# dead end there. The loadout manager refuses the same links.
slot_leaves_models() {
    local path=$SLOT target n=0
    while [[ -L "$path" ]]; do
        target=$(readlink "$path")
        [[ "$target" != /* ]] || return 0
        [[ "$target" != ../* || "$(dirname "$path")" != "$VLLM_DIR" ]] || return 0
        path="$(dirname "$path")/$target"
        n=$((n + 1))
        (( n <= 40 )) || return 0
    done
    [[ "$(realpath "$path")" != "$(realpath "$VLLM_DIR")"/* ]]
}

echo "[2/4] Checking the model for vllm-4gpu..."
slot_target=$(readlink "$SLOT" || true)
if [[ -d "$SLOT" && ! "$SLOT" -ef "$MODEL_DIR" ]]; then
    if slot_leaves_models; then
        echo "ERROR: vLLM cannot reach the model behind $SLOT -> $slot_target: its container sees only $VLLM_DIR." >&2
        echo "  Put the model folder itself in $VLLM_DIR and use a relative link to it:" >&2
        echo "    ln -sfn <folder name> $SLOT" >&2
        echo "  For the default model: rm $SLOT, then run this script again." >&2
        exit 1
    fi
    problem=$(model_problem "$SLOT")
    if [[ -n "$problem" ]]; then
        echo "ERROR: $SLOT (${slot_target:-a folder, not a link}) is not a usable model: $problem." >&2
        if [[ -L "$SLOT" ]]; then
            echo "  Finish its download, or choose another model for slot 4gpu (loadout manager UI, Models)." >&2
        else
            echo "  Move that folder away, then run this script again for the default model." >&2
        fi
        exit 1
    fi
    echo "  Keeping the model you have set: $SLOT -> ${slot_target:-(a folder)}, not the default $DEFAULT_MODEL."
    if [[ -L "$SLOT" ]]; then
        echo "  For the default model: rm $SLOT, run this script again, and if vllm-4gpu was"
        echo "  already running: docker restart vllm-4gpu"
    fi
else
    if [[ -n "$slot_target" && "$slot_target" != "$DEFAULT_MODEL" && ! -e "$SLOT" ]]; then
        phase_warning "  WARNING: $SLOT points to $slot_target, which does not exist; using the default model." >&2
    fi
    if [[ -e "$MODEL_DIR/.downloading" ]]; then
        echo "ERROR: the download of $DEFAULT_MODEL in the loadout manager UI is not finished." >&2
        echo "  If it is still running, let it finish. If it was cancelled or failed, resume it on" >&2
        echo "  the Models page, or delete the unfinished model there. Then run this script again." >&2
        exit 1
    fi
    problem=$(default_model_problem)
    if [[ -n "$problem" ]]; then
        if [[ -f "$MODEL_DIR/config.json" ]]; then
            echo "  $MODEL_DIR is incomplete: $problem. Downloading the rest..."
        else
            echo "  Downloading Qwen/Qwen3.8-27B-FP8 (~31 GB) to $MODEL_DIR..."
        fi
        # shellcheck source=lib/hf-hub.sh
        source "$REPO_ROOT/scripts/lib/hf-hub.sh"   # no pip3 into the system Python (PEP 668, #291)
        ensure_hf_hub || exit 1
        # Files that are complete are not downloaded again.
        huggingface-cli download Qwen/Qwen3.8-27B-FP8 --local-dir "$MODEL_DIR" --exclude '*.gguf'
        problem=$(default_model_problem)
        if [[ -n "$problem" ]]; then
            echo "ERROR: $MODEL_DIR is still not complete after the download: $problem." >&2
            exit 1
        fi
    fi
    if [[ "$slot_target" != "$DEFAULT_MODEL" ]]; then
        # relative target: it must resolve inside the container too (/models/large)
        ln -sfn "$DEFAULT_MODEL" "$SLOT"
    fi
    echo "  ✓ $SLOT -> $(readlink "$SLOT")"
fi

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
echo "[4/4] Starting vllm-4gpu ($(readlink "$SLOT" || echo large)) and vllm-embed..."
to_start=()
for c in vllm-4gpu vllm-embed; do
    if container_running "$c"; then
        echo "  $c is already running; leaving it as is"
        # Never recreate it here (a restart reloads the model: minutes of
        # downtime), but do not stay silent when it no longer matches the repo.
        if compose_config_drifted "$c" "$REPO_ROOT/docker/compose.inference.yml" "$c"; then
            phase_warning "  WARNING: $c was created from an older compose config than the one in this repo" >&2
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
MODEL_TIMEOUT=$(wait_seconds "${PHASE03_MODEL_TIMEOUT:-900}" 900 PHASE03_MODEL_TIMEOUT)
EMBED_TIMEOUT=$(wait_seconds "${PHASE03_EMBED_TIMEOUT:-300}" 300 PHASE03_EMBED_TIMEOUT)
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
echo "Optional: the pair A profile (GPU 0+3; it stops the default stack)."
if [[ -z "$(default_model_problem)" ]]; then
    echo "It serves /data/models/vllm/current. If that does not exist yet, the default model fits there too:"
    echo "    ln -sfn qwen3.8-27b-fp8 /data/models/vllm/current"
else
    echo "It serves /data/models/vllm/current: choose a model for slot pair-a in the loadout manager UI (Models)."
fi
echo "It is then served as current-model, and also under the finetune name set for vllm-pair-a in"
echo "docker/compose.inference.yml: change that name to match. Then start it:"
echo "    curl -X POST http://localhost:8800/activate/inference-pair-a"
