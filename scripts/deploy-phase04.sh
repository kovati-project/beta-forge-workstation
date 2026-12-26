#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 04: Image Inference Stack
# Run on the workstation as kasemo.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/deploy-phase04.sh [-h|--help]

Deploys Phase 04, image inference: starts rembg. When ComfyUI is running (the
image-studio loadout) without ComfyUI-Manager, installs that and restarts it. Runs
setup-storage-phase04.sh if the /data directories are missing, and removes a
stopped comfyui or rembg container left by another compose project. A failed
Manager install still exits 0, and ends with "completed with warnings".

Environment:
  PHASE04_REMBG_TIMEOUT    seconds to wait for rembg (default 180)
  PHASE04_COMFYUI_TIMEOUT  seconds to wait for ComfyUI after a restart (default 300)
  REMOVE_ORPHAN_FORCE=1    also remove such a container while it is running
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/loadout-state.sh
source "$REPO_ROOT/scripts/lib/loadout-state.sh"      # container_running
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"     # wait_for_url (#291)
COMFYUI_TIMEOUT="${PHASE04_COMFYUI_TIMEOUT:-300}"
REMBG_TIMEOUT="${PHASE04_REMBG_TIMEOUT:-180}"

echo "=== Phase 04: Image Inference Deploy ==="
echo ""

# Nothing is applied from a docker/.env that a failed write may have cut short.
env_file_complete "$REPO_ROOT/docker/.env" || exit 1

# ── Verify compose file exists ────────────────────────────────────────────────
if [[ ! -f "$REPO_ROOT/docker/compose.studio.yml" ]]; then
    echo "ERROR: Expected compose file at $REPO_ROOT/docker/compose.studio.yml"
    exit 1
fi

# ── 1. Storage check ──────────────────────────────────────────────────────────
echo "[1/3] Verifying storage layout..."
for dir in /data/models/comfyui/checkpoints /data/outputs/comfyui; do
    if [[ ! -d "$dir" ]]; then
        echo "  Running setup-storage-phase04.sh..."
        bash "$REPO_ROOT/scripts/setup-storage-phase04.sh"
        break
    fi
done
echo "  ✓ Storage directories present"

# ── 2. Start core services ────────────────────────────────────────────────────
# Rembg (CPU) only. ComfyUI takes GPU0, so it belongs to a loadout (image-studio)
# and the loadout manager starts it: started here, after phase 03, its first job
# could run GPU0 out of memory under vLLM (#406).
echo "[2/3] Starting Rembg..."
remove_orphan comfyui ai-studio   # a stopped leftover would keep the loadout from creating it
remove_orphan rembg ai-studio
ensure_workstation_network
docker compose -f "$REPO_ROOT/docker/compose.studio.yml" up -d rembg
echo "  Waiting for Rembg (up to ${REMBG_TIMEOUT}s)..."
if wait_for_url http://localhost:8190/api "$REMBG_TIMEOUT" 5; then
    echo "  ✓ Rembg running"
else
    echo "  ✗ Rembg not responding after ${REMBG_TIMEOUT}s — check: docker logs rembg"
    exit 1
fi

# ── 3. ComfyUI Manager ────────────────────────────────────────────────────────
# Optional: images are generated without it, so a failure is a warning, not an
# exit. It still must not end in "Deploy complete".
MANAGER_FAILED=false
echo "[3/3] Installing ComfyUI Manager..."
if ! container_running comfyui; then
    echo "  -  Skipped: ComfyUI is not running. It starts with the image-studio loadout; activate it"
    echo "     (UI, or: curl -X POST http://localhost:8800/activate/image-studio) and run this script again."
elif docker exec comfyui test -d /opt/ComfyUI/custom_nodes/ComfyUI-Manager 2>/dev/null; then
    echo "  ✓ ComfyUI Manager already installed"
else
    # The clone is removed when pip fails: custom_nodes is a volume, and the next
    # run would report the Manager as already installed.
    docker exec comfyui bash -c "
        cd /opt/ComfyUI/custom_nodes && \
        git clone https://github.com/ltdrdata/ComfyUI-Manager && \
        { pip install -q -r ComfyUI-Manager/requirements.txt || { rm -rf ComfyUI-Manager; exit 1; }; }
    " && docker restart comfyui \
        && wait_for_url http://localhost:8188/system_stats "$COMFYUI_TIMEOUT" 5 \
        && echo "  ✓ ComfyUI Manager installed" \
        || MANAGER_FAILED=true
fi
MANAGER_WARNING="  ⚠ WARNING: ComfyUI Manager install failed or ComfyUI did not come back — check: docker logs comfyui, then run this script again."

echo ""
if $MANAGER_FAILED; then
    echo "=== Deploy completed with warnings ==="
    echo "$MANAGER_WARNING"
else
    echo "=== Deploy complete ==="
fi
echo ""
echo "Model downloads (run manually — bandwidth-dependent):"
echo ""
# A private venv (lib/hf-hub.sh): huggingface-cli is not on PATH on PEP 668 hosts (#291).
echo "  First, in the shell you download from (provides huggingface-cli):"
echo "    source \"$REPO_ROOT/scripts/lib/hf-hub.sh\" && ensure_hf_hub"
echo ""
echo "  SDXL base checkpoint:"
echo "    huggingface-cli download stabilityai/stable-diffusion-xl-base-1.0 \\"
echo "      --local-dir /data/models/comfyui/checkpoints/sdxl-base --include '*.safetensors'"
echo ""
echo "  SDXL VAE:"
echo "    huggingface-cli download madebyollin/sdxl-vae-fp16-fix \\"
echo "      --local-dir /data/models/comfyui/vae --include '*.safetensors'"
echo ""
echo "  Real-ESRGAN upscale model (used by ComfyUI's upscale nodes):"
echo "    wget -P /data/models/comfyui/upscale_models \\"
echo "      https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth"
echo ""
echo "  FLUX.1-dev (requires Black Forest Labs HF license):"
echo "    NOTE: FLUX.1-dev requires you to accept the license on Hugging Face."
echo "    If you do not have HF token with FLUX.1-dev access, visit:"
echo "      https://huggingface.co/black-forest-labs/FLUX.1-dev"
echo "    Accept the license, then:"
echo "    huggingface-cli login"
echo "    huggingface-cli download black-forest-labs/FLUX.1-dev \\"
echo "      --local-dir /data/models/comfyui/checkpoints/flux1-dev --include '*.safetensors'"
echo "    WARNING: FLUX.1-dev fills all 24GB of GPU0."
echo ""
echo "  After downloading, install recommended custom nodes via ComfyUI Manager UI:"
echo "    https://comfyui.ai.local (or http://localhost:8188 on this machine) → Manager → Install Missing Custom Nodes"
echo "    (ComfyUI runs while the image-studio loadout is active)"
echo "    Recommended: Impact Pack, Efficiency Nodes, ControlNet Aux, WAS Node Suite"
# Repeated here: the text above scrolls the first one away.
if $MANAGER_FAILED; then
    echo ""
    echo "=== Completed with warnings ==="
    echo "$MANAGER_WARNING"
fi
