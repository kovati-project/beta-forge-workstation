#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 04: Image Inference Stack
# Run on the workstation as kasemo.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/scripts/lib/workstation-host.sh"  # WORKSTATION_HOST (#51)
# shellcheck source=lib/container-helpers.sh
source "$REPO_ROOT/scripts/lib/container-helpers.sh"
# shellcheck source=lib/wait-helpers.sh
source "$REPO_ROOT/scripts/lib/wait-helpers.sh"     # wait_for_url (#291)
COMFYUI_TIMEOUT="${PHASE04_COMFYUI_TIMEOUT:-300}"

echo "=== Phase 04: Image Inference Deploy ==="
echo ""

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
echo "[2/3] Starting ComfyUI and Rembg..."
remove_orphan comfyui ai-studio
remove_orphan rembg ai-studio
docker compose -f "$REPO_ROOT/docker/compose.studio.yml" up -d comfyui rembg
echo "  Waiting for ComfyUI (up to ${COMFYUI_TIMEOUT}s)..."
if wait_for_url http://localhost:8188/system_stats "$COMFYUI_TIMEOUT" 5; then
    echo "  ✓ ComfyUI running"
else
    echo "  ✗ ComfyUI not responding after ${COMFYUI_TIMEOUT}s — check: docker logs comfyui"
    exit 1
fi

# ── 3. ComfyUI Manager ────────────────────────────────────────────────────────
echo "[3/3] Installing ComfyUI Manager..."
if docker exec comfyui test -d /opt/ComfyUI/custom_nodes/ComfyUI-Manager 2>/dev/null; then
    echo "  ✓ ComfyUI Manager already installed"
else
    docker exec comfyui bash -c "
        cd /opt/ComfyUI/custom_nodes && \
        git clone https://github.com/ltdrdata/ComfyUI-Manager && \
        pip install -q -r ComfyUI-Manager/requirements.txt
    " && docker restart comfyui \
        && wait_for_url http://localhost:8188/system_stats "$COMFYUI_TIMEOUT" 5 \
        && echo "  ✓ ComfyUI Manager installed" \
        || echo "  ✗ ComfyUI Manager install failed or ComfyUI did not come back — check: docker logs comfyui"
fi

echo ""
echo "=== Deploy complete ==="
echo ""
echo "Model downloads (run manually — bandwidth-dependent):"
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
echo "    WARNING: FLUX.1-dev fills all 24GB of GPU0. Only use when LLM inference is idle."
echo ""
echo "  After downloading, install recommended custom nodes via ComfyUI Manager UI:"
echo "    https://comfyui.ai.local (or http://localhost:8188 on this machine) → Manager → Install Missing Custom Nodes"
echo "    Recommended: Impact Pack, Efficiency Nodes, ControlNet Aux, WAS Node Suite"
