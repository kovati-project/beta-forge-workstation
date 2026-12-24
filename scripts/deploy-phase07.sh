#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 07: Training Pipeline
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"
# shellcheck source=lib/jupyter-token.sh
source "$REPO_ROOT/scripts/lib/jupyter-token.sh"

echo "=== Phase 07: Training Pipeline Deploy ==="
echo ""

# ── 1. Verify Loadout Manager ─────────────────────────────────────────────────
echo "[1/4] Checking Loadout Manager..."
if ! curl -sf http://localhost:8800/health &>/dev/null; then
    echo "  ✗ Loadout Manager not running — deploy Phase 06 first"
    exit 1
fi
echo "  ✓ Loadout Manager running at :8800"

# ── 2. Setup storage ──────────────────────────────────────────────────────────
echo "[2/4] Setting up dataset and checkpoint directories..."
bash "$REPO_ROOT/scripts/setup-storage-phase07.sh"

# ── 3. Verify training compose file ───────────────────────────────────────────
echo "[3/4] Verifying docker compose file..."
# compose.training.yml has no JUPYTER_TOKEN default: jupyterlab refuses to start without
# one. If it cannot be added, jupyterlab is skipped below (Label Studio is not affected).
JUPYTER_TOKEN_OK=1
ensure_jupyter_token || JUPYTER_TOKEN_OK=0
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
elif ! loadout_read_state; then
    START_JUPYTER=0
    JUPYTER_NOTE="not started: cannot tell which loadout holds GPU0 (no /status, no state file)"
elif [[ "$LOADOUT_SWITCHING" == "true" ]]; then
    START_JUPYTER=0
    JUPYTER_NOTE="not started: a loadout switch is in progress"
elif [[ -n "$LOADOUT_ACTIVE_PROFILE" && "$LOADOUT_ACTIVE_PROFILE" != "idle" ]]; then
    rc=0
    loadout_profile_uses_gpu "$LOADOUT_ACTIVE_PROFILE" 0 || rc=$?
    if [[ $rc -ne 1 ]]; then   # 0 = holds GPU0, 2 = unknown profile: both refuse
        START_JUPYTER=0
        JUPYTER_NOTE="not started: loadout '$LOADOUT_ACTIVE_PROFILE' holds GPU0"
    fi
fi

if (( START_JUPYTER && ! JUPYTER_TOKEN_OK )); then
    START_JUPYTER=0
    JUPYTER_NOTE="blocked: JUPYTER_TOKEN is not set in docker/.env (see the error above); jupyterlab would refuse to start"
fi

remove_orphan label-studio ai-training
targets=(label-studio)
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
docker compose -f "$REPO_ROOT/docker/compose.training.yml" up -d "${targets[@]}"
echo "  Waiting for startup (10s)..."
sleep 10

# Verify startup
if curl -sf http://localhost:8081 &>/dev/null; then
    echo "  ✓ Label Studio running at http://${WORKSTATION_HOST}:8081"
else
    echo "  ⚠  Label Studio not responding yet — check: docker logs label-studio"
fi

if (( START_JUPYTER )) || [[ "$JUPYTER_NOTE" == already* ]]; then
    if curl -sf http://localhost:8888/jupyter/login &>/dev/null; then
        echo "  ✓ JupyterLab running at http://${WORKSTATION_HOST}:8888/jupyter/"
    else
        echo "  ⚠  JupyterLab not responding yet — check: docker logs jupyterlab"
    fi
else
    echo "  -  JupyterLab skipped (see above)"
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
echo "   - Configure TOML file at configs/kohya/sdxl_lora.toml"
echo "   - Start training from Kohya UI"
echo ""
echo "3. Text LoRA workflow:"
echo "   - Prepare Alpaca format dataset in /data/datasets/text/formatted/"
echo "   - Activate profile: curl -X POST http://localhost:8800/activate/training-lora-text"
echo "   - Run: docker compose -f docker/compose.training.yml --profile training run axolotl accelerate launch -m axolotl.cli.train configs/axolotl/qlora_4gpu.yml"
echo ""
echo "4. Label Studio (annotation):"
echo "   - http://${WORKSTATION_HOST}:8081"
echo "   - Default: admin@local.dev / changeme"
echo "   - Create project with Image Captioning template"
echo "   - Import images from /data/datasets/images/raw/"
echo ""
echo "5. JupyterLab (experimentation):"
echo "   - http://${WORKSTATION_HOST}:8888"
echo "   - Token: check 'docker logs jupyterlab' for URL with token"
echo ""
echo "Troubleshooting:"
echo "  - Check GPU assignment: docker inspect kohya | grep NVIDIA_VISIBLE_DEVICES"
echo "  - Monitor training: docker logs -f kohya"
echo "  - Free GPUs: curl -X POST http://localhost:8800/stop"
