#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Creates /data/ directory structure for AI workstation.
# Run once on the workstation as a user with sudo.
# Safe to re-run — uses mkdir -p throughout.
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/setup-storage.sh [-h|--help]

Creates the base directories under /data with sudo (loadout-manager, models/vllm,
models/hf-cache, docker, checkpoints, datasets) and gives the models, checkpoints and
datasets ones to the user running it, also under sudo. Only a directory that still
belongs to root changes owner, never what is inside it. Safe to re-run.
A /data that is a disk of its own and holds no file yet is marked as the data disk
(mark-data-disk.sh).
USAGE
}
# shellcheck source=lib/args.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/args.sh"
no_args "$@"
# shellcheck source=lib/storage-owner.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/storage-owner.sh"

# sudo adds the caller's umask to its own: keep new directories traversable
umask 022

sudo mkdir -p /data/loadout-manager
sudo mkdir -p /data/models/vllm
sudo mkdir -p /data/models/hf-cache
sudo mkdir -p /data/docker
sudo mkdir -p /data/checkpoints
sudo mkdir -p /data/datasets

# The invoking user owns the model and data directories, also under `sudo bash ...`. As plain root
# there is no such user: ownership is left as it is.
OWNER=$(run_owner)
if [ "${OWNER%:*}" != 0 ]; then
    own_dirs "$OWNER" /data/models /data/models/{vllm,hf-cache} /data/checkpoints /data/datasets
fi

# A run under umask 077, before this script set its own, left these closed to all but root.
closed=$(sudo find /data /data/loadout-manager -maxdepth 0 -type d -uid 0 -perm 700) ||
    echo "NOTE: could not check who can open /data and /data/loadout-manager."
if [ -n "$closed" ]; then
    echo "NOTE: only root can open ${closed//$'\n'/ }. If that is not on purpose:"
    echo "  sudo chmod 755 ${closed//$'\n'/ }"
fi

# A new data disk is marked; any other gets one line that says how (mark-data-disk.sh)
bash "$(dirname "${BASH_SOURCE[0]}")/mark-data-disk.sh" --new-disk /data \
    || echo "Data disk: not marked (see above). Later: bash scripts/mark-data-disk.sh"

echo "Storage layout created:"
df -h /data 2>/dev/null || df -h /
echo ""
echo "Directories:"
ls -la /data/
