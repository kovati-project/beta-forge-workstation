#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Creates /data/ directories for image inference stack (Phase 04).
# Safe to re-run.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/setup-storage-phase04.sh [-h|--help]

Creates the image inference directories under /data/models, /data/outputs,
/data/comfyui and /data/invokeai with sudo, and gives /data/models/comfyui,
/data/models/invokeai, /data/outputs, /data/comfyui and /data/invokeai to the
user running it, also under sudo. Safe to re-run.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

sudo mkdir -p /data/models/comfyui/checkpoints
sudo mkdir -p /data/models/comfyui/loras
sudo mkdir -p /data/models/comfyui/vae
sudo mkdir -p /data/models/comfyui/controlnet
sudo mkdir -p /data/models/comfyui/embeddings
sudo mkdir -p /data/models/comfyui/upscale_models
sudo mkdir -p /data/models/invokeai
sudo mkdir -p /data/outputs/comfyui
sudo mkdir -p /data/outputs/invokeai
sudo mkdir -p /data/outputs/upscaled
sudo mkdir -p /data/outputs/rembg
# State that must outlive the containers (compose.studio.yml): ComfyUI's saved
# workflows, settings and uploads, and InvokeAI's root (invokeai.yaml).
sudo mkdir -p /data/comfyui/user
sudo mkdir -p /data/comfyui/input
sudo mkdir -p /data/invokeai

# The invoking user owns these trees, also under `sudo bash ...`. As plain root
# there is no such user: ownership is left as it is.
OWNER_UID="${SUDO_UID:-$(id -u)}"
OWNER_GID="${SUDO_GID:-$(id -g)}"
if [ "$OWNER_UID" != 0 ]; then
    sudo chown -R "$OWNER_UID:$OWNER_GID" /data/models/comfyui /data/models/invokeai /data/outputs /data/comfyui /data/invokeai
fi
# invokeai.yaml may hold API tokens: not for other users of the host
sudo chmod 750 /data/invokeai

echo "Phase 04 storage layout created."
ls -la /data/models/ /data/outputs/
