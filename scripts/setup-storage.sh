#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Creates /data/ directory structure for AI workstation.
# Run once on the workstation as a user with sudo.
# Safe to re-run — uses mkdir -p throughout.
set -euo pipefail

sudo mkdir -p /data/loadout-manager
sudo mkdir -p /data/models/vllm
sudo mkdir -p /data/models/hf-cache
sudo mkdir -p /data/docker
sudo mkdir -p /data/checkpoints
sudo mkdir -p /data/datasets

# The invoking user owns the model and data trees, also under `sudo bash ...`. As plain root
# there is no such user: ownership is left as it is.
OWNER_UID="${SUDO_UID:-$(id -u)}"
OWNER_GID="${SUDO_GID:-$(id -g)}"
if [ "$OWNER_UID" != 0 ]; then
    sudo chown -R "$OWNER_UID:$OWNER_GID" /data/models /data/checkpoints /data/datasets
fi

echo "Storage layout created:"
df -h /data 2>/dev/null || df -h /
echo ""
echo "Directories:"
ls -la /data/
