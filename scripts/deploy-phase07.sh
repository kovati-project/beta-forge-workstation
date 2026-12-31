#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 07: Training Pipeline
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase07.sh [-h|--help]

Deploys Phase 07, training: runs setup-storage-phase07.sh (sudo), adds
JUPYTER_TOKEN to docker/.env when it is missing, then starts Label Studio and,
when the active loadout leaves GPU0 free, JupyterLab. Phase 06 must be running.

Environment:
  PHASE07_TIMEOUT             seconds to wait for each service (default 300)
  PHASE07_FORCE_JUPYTERLAB=1  start JupyterLab without checking GPU0
  DISABLED_SERVICES           label-studio in it: not started (default: docker/.env)
  REMOVE_ORPHAN_FORCE=1       remove a running container of these names that
                              belongs to another compose project
  REMOVE_ORPHAN_NEW_VOLUMES=1 remove such a container although the new one would
                              not use its volumes (they are kept)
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
# shellcheck source=lib/jupyter-token.sh
source "$REPO_ROOT/scripts/lib/jupyter-token.sh"
# shellcheck source=lib/jupyter-gpu.sh
source "$REPO_ROOT/scripts/lib/jupyter-gpu.sh"         # jupyter_gpu0_free
# shellcheck source=lib/optional-services.sh
source "$REPO_ROOT/scripts/lib/optional-services.sh"   # DISABLED_SERVICES (#385)
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"        # wait_for_url (#291)
TRAINING_TIMEOUT=$(wait_seconds "${PHASE07_TIMEOUT:-300}" 300 PHASE07_TIMEOUT)   # per service

echo "=== Phase 07: Training Pipeline Deploy ==="
echo ""

# ── 1. Verify Loadout Manager ─────────────────────────────────────────────────
echo "[1/4] Checking Loadout Manager..."
if ! curl -sf --max-time 10 http://localhost:8800/health &>/dev/null; then
    echo "  ✗ Loadout Manager not answering on :8800 — deploy Phase 06 first"
    exit 1
fi
echo "  ✓ Loadout Manager running at :8800"

# ── 2. Setup storage ──────────────────────────────────────────────────────────
echo "[2/4] Setting up dataset and checkpoint directories..."
STORAGE_OUT=$(bash "$REPO_ROOT/scripts/setup-storage-phase07.sh") || { rc=$?; printf '%s\n' "$STORAGE_OUT"; exit "$rc"; }
printf '%s\n' "$STORAGE_OUT"
# its NOTEs on file owners once more at the end, however the deploy ends
trap 'sed -n "/^NOTE:/,/^\$/p" <<<"$STORAGE_OUT"' EXIT

# ── 3. Verify training compose file ───────────────────────────────────────────
echo "[3/4] Verifying docker compose file..."
# compose.training.yml has no JUPYTER_TOKEN default: jupyterlab refuses to start without
# one, or with the old "changeme". Then it is skipped below and does not fail the phase
# (Label Studio is not affected).
JUPYTER_TOKEN_OK=1
ensure_jupyter_token || JUPYTER_TOKEN_OK=0
# a write of docker/.env that did not finish: apply nothing from a cut-short file
env_file_complete "$REPO_ROOT/docker/.env" || exit 1
jupyter_token_usable || JUPYTER_TOKEN_OK=0
if [[ ! -f "$REPO_ROOT/docker/compose.training.yml" ]]; then
    echo "  ✗ docker/compose.training.yml not found"
    exit 1
fi
docker compose -f "$REPO_ROOT/docker/compose.training.yml" config > /dev/null || {
    echo "  ✗ docker/compose.training.yml is invalid"
    exit 1
}
echo "  ✓ Compose file valid"

# ── 4. Start services ─────────────────────────────────────────────────────────
# Label Studio is CPU-only. JupyterLab reserves GPU0 (behind the `notebook`
# compose profile), where a loadout's vLLM may be serving: a notebook that
# touches the GPU can OOM it (#123/#134). So jupyterlab is started only when
# the active loadout does not hold GPU0. A running jupyterlab is left alone, and
# PHASE07_FORCE_JUPYTERLAB=1 overrides the check (you accept sharing GPU0).
echo "[4/4] Starting training services (Label Studio, JupyterLab)..."
START_JUPYTER=1
JUPYTER_NOTE=""
if container_running jupyterlab; then
    START_JUPYTER=0
    JUPYTER_NOTE="already running; left as is"
elif [[ "${PHASE07_FORCE_JUPYTERLAB:-}" == "1" ]]; then
    echo "  PHASE07_FORCE_JUPYTERLAB=1: starting jupyterlab without checking GPU0"
elif ! jupyter_gpu0_free; then
    START_JUPYTER=0
    JUPYTER_NOTE="not started: $JUPYTER_GPU0_REASON"
fi

if (( START_JUPYTER && ! JUPYTER_TOKEN_OK )); then
    START_JUPYTER=0
    JUPYTER_NOTE="blocked: JUPYTER_TOKEN is not set in docker/.env, or is still 'changeme'; jupyterlab would refuse to start"
fi

# Opted out (DISABLED_SERVICES): not created, not started, not waited for, as in
# start-all.sh. A container that already exists is left alone.
START_LABEL_STUDIO=1
targets=()
if service_disabled label-studio; then
    START_LABEL_STUDIO=0
    echo "  -  label-studio is in DISABLED_SERVICES; not starting it"
else
    remove_orphan label-studio ai-training
    targets+=(label-studio)
fi
if (( START_JUPYTER )); then
    remove_orphan jupyterlab ai-training
    targets+=(jupyterlab)
else
    echo "  ⚠  jupyterlab: $JUPYTER_NOTE"
    if [[ "$JUPYTER_NOTE" == not\ started* ]]; then
        echo "     Switch to a loadout that leaves GPU0 free (e.g. training-lora-image), or"
        echo "     PHASE07_FORCE_JUPYTERLAB=1 bash scripts/deploy-phase07.sh to share GPU0 anyway."
    fi
fi
ensure_workstation_network
# With no target, `up -d` would start every unprofiled service (label-studio).
if (( ${#targets[@]} )); then
    docker compose -f "$REPO_ROOT/docker/compose.training.yml" up -d "${targets[@]}"
fi

# Verify startup (#291): a phase that "completes" with a service down hides it.
echo "  Waiting for the services (up to ${TRAINING_TIMEOUT}s each)..."
DOWN=()
if (( START_LABEL_STUDIO )); then
    if wait_for_url http://localhost:8081 "$TRAINING_TIMEOUT" 3; then
        echo "  ✓ Label Studio running (https://ai.local/label-studio/)"
    else
        echo "  ✗ Label Studio not responding after ${TRAINING_TIMEOUT}s — check: docker logs label-studio"
        DOWN+=(label-studio)
    fi
else
    echo "  -  Label Studio skipped (DISABLED_SERVICES)"
fi

if (( START_JUPYTER )) || [[ "$JUPYTER_NOTE" == already* ]]; then
    # Without a usable token it may be restarting by design: ask once, do not wait.
    jupyter_limit=$TRAINING_TIMEOUT
    (( JUPYTER_TOKEN_OK )) || jupyter_limit=0
    # A running container from before the /jupyter base URL answers 404 there for
    # good: say so instead of waiting out the timeout (#455). Not recreated here,
    # that would end its running kernels.
    jupyter_code=""
    if [[ "$JUPYTER_NOTE" == already* ]]; then
        jupyter_code=$(curl -s --max-time 5 -o /dev/null -w '%{http_code}' http://localhost:8888/jupyter/login 2>/dev/null) || true
    fi
    if [[ "$jupyter_code" == 404 ]]; then
        echo "  ✗ JupyterLab answers 404 at /jupyter/login: its container was created before the"
        echo "     /jupyter base URL. Recreate it (ends running notebook kernels; files in"
        echo "     /data/notebooks are kept):"
        echo "       docker compose -f docker/compose.training.yml up -d --force-recreate jupyterlab"
        if (( JUPYTER_TOKEN_OK )); then
            DOWN+=(jupyterlab)
        else
            echo "     Set a real JUPYTER_TOKEN in docker/.env first: it is empty or 'changeme'."
        fi
    elif wait_for_url http://localhost:8888/jupyter/login "$jupyter_limit" 3; then
        echo "  ✓ JupyterLab running at https://ai.local/jupyter/ (port 8888 is loopback only)"
    elif (( ! JUPYTER_TOKEN_OK )); then
        echo "  ⚠  JupyterLab refuses to start: JUPYTER_TOKEN in docker/.env is empty or 'changeme'."
        echo "     Set a real one, then: docker compose -f docker/compose.training.yml up -d jupyterlab"
    else
        echo "  ✗ JupyterLab not responding after ${TRAINING_TIMEOUT}s — check: docker logs jupyterlab"
        DOWN+=(jupyterlab)
    fi
else
    echo "  -  JupyterLab skipped (see above)"
fi

if (( ${#DOWN[@]} )); then
    echo "" >&2
    echo "=== Phase 07 FAILED: not responding: ${DOWN[*]} (the containers are left as they are) ===" >&2
    exit 1
fi

echo ""
echo "=== Deploy complete ==="
echo ""
echo "Next steps:"
echo ""
echo "1. Upload training data:"
echo "   - Images: /data/datasets/images/raw/"
echo "   - Text: /data/datasets/text/raw/"
echo ""
echo "2. Image LoRA workflow:"
echo "   - Activate Loadout Manager profile: curl -X POST http://localhost:8800/activate/training-lora-image"
echo "   - Access Kohya at https://kohya.ai.local (host port 7860 is loopback only: http://localhost:7860 on this machine)"
echo "   - Tag images with WD14 tagger or use Label Studio"
echo "   - Start training from the Kohya UI, or with configs/kohya/sdxl_lora.toml (its first lines give the command)"
echo ""
echo "3. Text LoRA workflow:"
echo "   - Prepare Alpaca format dataset in /data/datasets/text/formatted/"
echo "   - Choose the config: AXOLOTL_CONFIG in docker/.env, a file in configs/axolotl/ (default qlora_4gpu.yml)"
echo "   - Activate profile, which starts the training run at once: curl -X POST http://localhost:8800/activate/training-lora-text"
echo "   - Follow it: docker logs -f axolotl"
echo ""
echo "4. Label Studio (annotation):"
if (( START_LABEL_STUDIO )); then
    # Its pages link to the Caddy URL (LABEL_STUDIO_HOST); :8081 only serves /health.
    echo "   - https://ai.local/label-studio/"
    echo "   - Login: admin@local.dev, password LABEL_STUDIO_PASSWORD in docker/.env"
    echo "   - Create project with Image Captioning template"
    echo "   - Import images from /data/datasets/images/raw/"
else
    echo "   - Off on this host (DISABLED_SERVICES in docker/.env). To use it, remove"
    echo "     label-studio from that line and run this script again."
fi
echo ""
echo "5. JupyterLab (experimentation):"
echo "   - https://ai.local/jupyter/ (port 8888 is loopback only)"
echo "   - Token: JUPYTER_TOKEN in docker/.env"
echo ""
echo "Troubleshooting:"
echo "  - Check GPU assignment: docker inspect kohya | grep NVIDIA_VISIBLE_DEVICES"
echo "  - Monitor training: docker logs -f kohya"
echo "  - Free GPUs: curl -X POST http://localhost:8800/stop"
