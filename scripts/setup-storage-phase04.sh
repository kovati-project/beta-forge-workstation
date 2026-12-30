#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Creates /data/ directories for image inference stack (Phase 04).
# Safe to re-run.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/setup-storage-phase04.sh [-h|--help]

Creates the image inference directories under /data/models and /data/outputs
with sudo, and gives the ones in /data/models/comfyui, /data/models/invokeai and
/data/outputs to the user running it, also under sudo. Only a directory that still
belongs to root changes owner, never what is inside it. Safe to re-run.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"
# shellcheck source=lib/storage-owner.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/storage-owner.sh"

# sudo adds the caller's umask to its own: keep new directories traversable
umask 022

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

# The invoking user owns these directories, also under `sudo bash ...`. As plain root
# there is no such user: ownership is left as it is.
OWNER_UID="${SUDO_UID:-$(id -u)}"
OWNER_GID="${SUDO_GID:-$(id -g)}"
if [ "$OWNER_UID" != 0 ]; then
    own_dirs "$OWNER_UID:$OWNER_GID" \
        /data/models/comfyui /data/models/comfyui/{checkpoints,loras,vae,controlnet,embeddings,upscale_models} \
        /data/models/invokeai /data/outputs /data/outputs/{comfyui,invokeai,upscaled,rembg}
fi

echo "Phase 04 storage layout created."
ls -la /data/models/ /data/outputs/
