#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Setup Phase 07: Dataset and checkpoint directories
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/setup-storage-phase07.sh [-h|--help]

Creates the dataset, checkpoint, model, output, notebook and n8n directories
under /data with sudo, and gives them to the user running it, also under sudo
(the n8n ones to uid 1000; /data/unsloth stays as it is, owned by root when
new). Apart from /data/n8n and /data/n8n-files, only a directory that still
belongs to root changes owner; what is inside never does. Safe to re-run.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"
# shellcheck source=lib/storage-owner.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/storage-owner.sh"

# sudo adds the caller's umask to its own: keep new directories traversable
umask 022

echo "=== Phase 07: Storage Setup ==="
echo ""

# Create dataset directories
echo "Creating dataset directories..."
sudo mkdir -p /data/datasets/{images,text,audio}
sudo mkdir -p /data/datasets/images/{raw,tagged,rejected}
sudo mkdir -p /data/datasets/text/{raw,formatted,validation}
sudo mkdir -p /data/datasets/audio/{raw,processed}

# Create checkpoint directories
echo "Creating checkpoint directories..."
sudo mkdir -p /data/checkpoints/{kohya,axolotl,unsloth}
# Unsloth image state: notebooks/HF cache (/workspace) and Studio data (#95)
sudo mkdir -p /data/unsloth/{workspace,studio}

# Create model directories required by training and studio services
echo "Creating model directories..."
sudo mkdir -p /data/models/comfyui/{loras,checkpoints,vae,controlnet,embeddings,upscale_models}
sudo mkdir -p /data/models/{vllm,hf-cache,whisper,piper,invokeai}
sudo mkdir -p /data/outputs/{comfyui,invokeai,upscaled,rembg}
sudo mkdir -p /data/audio

# Create notebooks directory
echo "Creating notebooks directory..."
sudo mkdir -p /data/notebooks

# Create agentic service directories (bind mounts instead of named volumes)
echo "Creating agentic service directories..."
sudo mkdir -p /data/n8n
sudo mkdir -p /data/n8n-files

# The invoking user owns these directories, also under `sudo bash ...`. As plain root
# there is no such user: ownership is left as it is.
echo "Setting permissions..."
OWNER_UID="${SUDO_UID:-$(id -u)}"
OWNER_GID="${SUDO_GID:-$(id -g)}"
if [ "$OWNER_UID" != 0 ]; then
    own_dirs "$OWNER_UID:$OWNER_GID" \
        /data/datasets /data/datasets/{images,text,audio} /data/datasets/images/{raw,tagged,rejected} \
        /data/datasets/text/{raw,formatted,validation} /data/datasets/audio/{raw,processed} \
        /data/checkpoints /data/checkpoints/{kohya,axolotl,unsloth} /data/notebooks \
        /data/models /data/models/comfyui /data/models/comfyui/{loras,checkpoints,vae,controlnet,embeddings,upscale_models} \
        /data/models/{vllm,hf-cache,whisper,piper,invokeai} \
        /data/outputs /data/outputs/{comfyui,invokeai,upscaled,rembg} /data/audio
fi
# Not recursive: a re-run must not rewrite the modes of the files in these trees (#407)
sudo chmod 755 /data/datasets /data/checkpoints /data/notebooks /data/models /data/outputs /data/audio
# n8n runs as uid 1000 inside the container. The two directories only: what is in them
# keeps its owner (-h: a link is not followed).
sudo chown -h 1000:1000 /data/n8n /data/n8n-files
if [ -n "$(sudo find /data/n8n -mindepth 1 -maxdepth 1 ! -uid 1000 -print -quit)" ]; then
    echo "NOTE: not everything in /data/n8n belongs to uid 1000, which n8n runs as. If n8n"
    echo "cannot read or write it:"
    echo "  sudo chown -R 1000:1000 /data/n8n"
fi

echo ""
echo "✓ All directories created:"
echo "  - /data/datasets/{images,text,audio}/{raw,formatted,etc}"
echo "  - /data/checkpoints/{kohya,axolotl,unsloth}"
echo "  - /data/models/comfyui/{loras,checkpoints,vae,controlnet,embeddings,upscale_models}"
echo "  - /data/models/{vllm,hf-cache,whisper,piper,invokeai}"
echo "  - /data/outputs/{comfyui,invokeai,upscaled,rembg}"
echo "  - /data/audio"
echo "  - /data/notebooks"
echo ""
echo "Next: Upload training data to these directories"
