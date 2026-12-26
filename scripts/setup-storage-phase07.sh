#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Setup Phase 07: Dataset and checkpoint directories
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/setup-storage-phase07.sh [-h|--help]

Creates the dataset, checkpoint, model, output, notebook, ComfyUI and InvokeAI
state and n8n directories under /data with sudo, and gives them to the user
running it (the n8n ones to uid 1000; /data/unsloth stays as it is, owned by
root when new). Run it as yourself, not with sudo, or they end up owned by root.
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"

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
# ComfyUI's workflows, settings and uploads; InvokeAI's root (compose.studio.yml)
sudo mkdir -p /data/comfyui/{user,input}
sudo mkdir -p /data/invokeai

# Create notebooks directory
echo "Creating notebooks directory..."
sudo mkdir -p /data/notebooks

# Create agentic service directories (bind mounts instead of named volumes)
echo "Creating agentic service directories..."
sudo mkdir -p /data/n8n
sudo mkdir -p /data/n8n-files

# Set ownership to current user
echo "Setting permissions..."
sudo chown -R "$(id -u):$(id -g)" /data/datasets /data/checkpoints /data/notebooks /data/models /data/outputs /data/audio /data/comfyui /data/invokeai /data/n8n /data/n8n-files
# Not recursive: a re-run must not rewrite the modes of the files in these trees (#407)
sudo chmod 755 /data/datasets /data/checkpoints /data/notebooks /data/models /data/outputs /data/audio
# invokeai.yaml may hold API tokens: not for other users of the host
sudo chmod 750 /data/invokeai
# n8n runs as uid 1000 inside the container
sudo chown -R 1000:1000 /data/n8n /data/n8n-files

echo ""
echo "✓ All directories created:"
echo "  - /data/datasets/{images,text,audio}/{raw,formatted,etc}"
echo "  - /data/checkpoints/{kohya,axolotl,unsloth}"
echo "  - /data/models/comfyui/{loras,checkpoints,vae,controlnet,embeddings,upscale_models}"
echo "  - /data/models/{vllm,hf-cache,whisper,piper,invokeai}"
echo "  - /data/outputs/{comfyui,invokeai,upscaled,rembg}"
echo "  - /data/audio"
echo "  - /data/notebooks"
echo "  - /data/comfyui/{user,input}"
echo "  - /data/invokeai"
echo ""
echo "Next: Upload training data to these directories"
