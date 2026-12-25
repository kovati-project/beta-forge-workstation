#!/usr/bin/env bash
# install-nvidia.sh — Phase 02 Step 2
# Brief ID: P02S2-001
#
# Installs the NVIDIA driver on Ubuntu 26.04 LTS Server (595 by default, the
# version the reference workstation runs). Override with DRIVER_VERSION=<n>.
# Without it, an installed branch newer than 595 is kept.
#
# Keeps the installed kernel module flavour (open or proprietary); with no driver
# it installs proprietary, or open when a GPU needs it (Blackwell and newer).
# DRIVER_FLAVOUR=open|proprietary overrides.
#
# Run it from a checkout of the repository: it uses scripts/lib/nvidia-driver.sh
# and stops, changing nothing, when that file is not there.
#
# The floor is 580: the pinned vLLM image is built on CUDA 13.0 (driver >= 580)
# and the Unsloth image on CUDA 12.8 (>= 570). The container toolkit refuses to
# start an image whose NVIDIA_REQUIRE_CUDA the host driver cannot meet, so an
# older driver installs cleanly and then fails at the first profile switch.
# Run as a normal user with sudo privileges from the physical/BMC console.
# Safe to re-run (idempotent).
#
# Does NOT install CUDA toolkit (Step 4) or Docker (Step 5).

set -euo pipefail

REQUESTED_VERSION="${DRIVER_VERSION:-}"   # empty: the default, never a downgrade
DRIVER_VERSION="${DRIVER_VERSION:-595}"
MIN_DRIVER_VERSION=580

# A plain branch number such as 595: the package is nvidia-driver-<n>, and
# "580.95.05" or "595-open" would break (or slip past) the arithmetic below.
if [[ ! "$DRIVER_VERSION" =~ ^[0-9]+$ ]]; then
    echo "DRIVER_VERSION must be a driver branch number such as 595 (got '${DRIVER_VERSION}')." >&2
    exit 1
fi
if (( DRIVER_VERSION < MIN_DRIVER_VERSION )); then
    echo "DRIVER_VERSION=${DRIVER_VERSION} is below ${MIN_DRIVER_VERSION}; the vLLM and Unsloth images need CUDA 12.8+/13.0." >&2
    exit 1
fi

# Which driver step 3 installs. Decided before anything is changed, so a refusal
# leaves the host as it was.
SCRIPT_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
NVIDIA_LIB="${SCRIPT_DIR}/../../scripts/lib/nvidia-driver.sh"
if [[ ! -f "$NVIDIA_LIB" ]]; then
    echo "Missing ${NVIDIA_LIB}: run this script from a checkout of the repository. Nothing was changed." >&2
    exit 1
fi
log_warn() { echo "[WARN] $1"; }
log_error() { echo "[ERROR] $1" >&2; }
# shellcheck source=../../scripts/lib/nvidia-driver.sh
source "$NVIDIA_LIB"
nvidia_resolve_install "$DRIVER_VERSION" "$REQUESTED_VERSION"

CUDA_KEYRING_DEB="cuda-keyring_1.1-1_all.deb"
CUDA_REPO_URL="https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2604/x86_64"

# ---------------------------------------------------------------------------
# 1. Blacklist nouveau
# ---------------------------------------------------------------------------
BLACKLIST_FILE="/etc/modprobe.d/blacklist-nouveau.conf"

if [[ ! -f "$BLACKLIST_FILE" ]]; then
    echo "[1/4] Blacklisting nouveau driver..."
    cat <<EOF | sudo tee "$BLACKLIST_FILE"
blacklist nouveau
options nouveau modeset=0
EOF
    sudo update-initramfs -u
    echo "      nouveau blacklisted and initramfs updated."
else
    echo "[1/4] nouveau already blacklisted — skipping."
fi

# ---------------------------------------------------------------------------
# 2. Add NVIDIA/CUDA package repository
# ---------------------------------------------------------------------------
if ! dpkg -l cuda-keyring &>/dev/null; then
    echo "[2/4] Adding NVIDIA CUDA package repository..."
    TMP_DEB="$(mktemp -d)/${CUDA_KEYRING_DEB}"
    wget -q -O "$TMP_DEB" "${CUDA_REPO_URL}/${CUDA_KEYRING_DEB}"
    sudo dpkg -i "$TMP_DEB"
    rm -f "$TMP_DEB"
    sudo apt-get update -q
    echo "      CUDA repository added."
else
    echo "[2/4] CUDA repository keyring already installed — skipping."
    sudo apt-get update -q
fi

# ---------------------------------------------------------------------------
# 3. Install NVIDIA driver
# ---------------------------------------------------------------------------
# Status "?i" is installed (held included). `dpkg -l` also succeeds for a removed
# package with config files left, which a flavour change leaves behind.
if [[ "$(dpkg-query -W -f='${db:Status-Abbrev}' "$NV_PACKAGE" 2>/dev/null)" != ?i* ]]; then
    echo "[3/4] Installing ${NV_PACKAGE} and ${NV_UTILS_PACKAGE}..."
    sudo apt-get install -y "$NV_PACKAGE" "$NV_UTILS_PACKAGE"
    echo "      Driver installed."
else
    echo "[3/4] ${NV_PACKAGE} already installed — skipping."
fi

# ---------------------------------------------------------------------------
# 4. Persistence mode (applied after reboot)
# ---------------------------------------------------------------------------
echo "[4/4] Persistence mode (nvidia-persistenced)..."
# The driver is not loaded until the reboot, so it cannot be enabled yet.
echo "      After the reboot run: bash scripts/enable-gpu-persistence.sh --apply"

# ---------------------------------------------------------------------------
# Done — prompt reboot
# ---------------------------------------------------------------------------
echo ""
echo "================================================================"
echo "  Installation complete."
echo "  A reboot is required to load the new driver and drop nouveau."
echo ""
echo "  After reboot, run:"
echo "    bash verify-drivers.sh"
echo "================================================================"
echo ""
read -rp "Reboot now? [y/N] " REBOOT_ANSWER
if [[ "${REBOOT_ANSWER,,}" == "y" ]]; then
    sudo reboot
fi
