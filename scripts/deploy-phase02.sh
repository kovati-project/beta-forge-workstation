#!/usr/bin/env bash
[ -n "${BASH_VERSION:-}" ] || { echo "ERROR: this script needs bash - run: bash $0" >&2; exit 1; }
# Deploy Phase 02: Host OS & Driver Baseline
# Run on the WORKSTATION (adapress) as kasemo.
# Requires physical/BMC console or SSH from jumpbox.
#
# This script handles everything up to and including the first reboot.
# After the reboot, re-run with: bash scripts/deploy-phase02.sh --post-reboot
#
# Step 2 keeps the installed NVIDIA kernel module flavour (open or proprietary);
# with no driver it installs proprietary, or open when a GPU needs it (Blackwell
# and newer). DRIVER_FLAVOUR=open|proprietary overrides, DRIVER_VERSION=<n> picks
# the branch; without it, an installed branch newer than 595 is kept.
#
# Docker is restarted (which stops running containers) only when daemon.json was
# written since Docker started, Docker is not running, or it has no nvidia runtime.
#
# Steps:
#   1. Base OS hardening + packages (including nodejs, npm)
#   2. Blacklist nouveau + NVIDIA driver install  → REBOOT
#   3. [post-reboot] Persistence mode (nvidia-persistenced)
#   4. [post-reboot] CUDA toolkit
#   5. [post-reboot] Docker + NVIDIA Container Toolkit
#   6. [post-reboot] NCCL config + Docker daemon.json
#   7. [post-reboot] NVLink validation script
#   8. [post-reboot] Storage layout

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
POST_REBOOT=false

for arg in "$@"; do
  case "$arg" in
    --post-reboot) POST_REBOOT=true ;;
    --help|-h)
      echo "Usage: $0 [--post-reboot]"
      echo "  Run without flags first. Reboot when prompted. Then re-run with --post-reboot."
      exit 0
      ;;
    *)
      echo "ERROR: unknown argument: $arg" >&2
      echo "Usage: $0 [--post-reboot]" >&2
      exit 2
      ;;
  esac
done

# ── Helpers ───────────────────────────────────────────────────────────────────
GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
step()  { echo ""; echo -e "${GREEN}[Phase 02]${NC} $*"; }
ok()    { echo -e "  ${GREEN}✓${NC} $*"; }
warn()  { echo -e "  ${YELLOW}⚠${NC} $*"; }
fail()  { echo -e "  ${RED}✗${NC} $*" >&2; exit 1; }
# What scripts/lib/nvidia-driver.sh reports through.
log_warn()  { warn "$*"; }
log_error() { echo -e "  ${RED}✗${NC} $*" >&2; }
# shellcheck source=lib/nvidia-driver.sh
source "$REPO_ROOT/scripts/lib/nvidia-driver.sh"
# shellcheck source=lib/docker-logs.sh
source "$REPO_ROOT/scripts/lib/docker-logs.sh"

# Temporary download files, removed however the script ends.
PARTIAL=""
KEYRING_DIR=""
remove_downloads() {
  [[ -z "$KEYRING_DIR" ]] || rm -rf "$KEYRING_DIR"
  [[ -z "$PARTIAL" ]] || sudo rm -f "$PARTIAL"
}
trap remove_downloads EXIT

echo "╔══════════════════════════════════════════════════╗"
echo "║        Phase 02 — Host OS & Driver Baseline      ║"
if $POST_REBOOT; then
echo "║                [post-reboot steps]                ║"
fi
echo "╚══════════════════════════════════════════════════╝"
echo ""

# ── Must run as non-root with sudo access ─────────────────────────────────────
[[ $EUID -ne 0 ]] || fail "Run as kasemo (not root). Script uses sudo internally."
sudo -n true 2>/dev/null || fail "Passwordless sudo required. Add to /etc/sudoers.d/ first."

# ═══════════════════════════════════════════════════════════════════════════════
# PRE-REBOOT STEPS (1 & 2)
# ═══════════════════════════════════════════════════════════════════════════════
if ! $POST_REBOOT; then

# ── Which driver step 2 installs ──────────────────────────────────────────────
# Decided before anything is changed, so a refusal leaves the host as it was.
# 595 is what the reference workstation runs; the floor is 580 because the pinned
# vLLM image is built on CUDA 13.0 (see configs/drivers/install-nvidia.sh).
REQUESTED_VERSION="${DRIVER_VERSION:-}"   # empty: the default, never a downgrade
DRIVER_VERSION="${DRIVER_VERSION:-595}"
if [[ ! "$DRIVER_VERSION" =~ ^[0-9]+$ ]] || (( DRIVER_VERSION < 580 )); then
  fail "DRIVER_VERSION must be a driver branch number >= 580 (got '${DRIVER_VERSION}'); vLLM needs CUDA 13.0"
fi
nvidia_resolve_install "$DRIVER_VERSION" "$REQUESTED_VERSION"

# ── Step 1: Base OS packages ──────────────────────────────────────────────────
step "Step 1/8 — Base OS hardening & packages"

sudo apt-get update -q
sudo apt-get full-upgrade -y -q
sudo apt-get install -y -q \
  build-essential git curl wget htop nvtop \
  net-tools iperf3 pciutils lshw \
  python3 python3-pip python3-venv \
  nodejs npm \
  tmux vim jq unzip \
  unattended-upgrades

ok "Base packages installed"

# Verify Node versions meet deploy-ui.sh requirement (>= 18)
NODE_VER=$(node --version | sed 's/v//' | cut -d. -f1)
NPM_VER=$(npm --version | cut -d. -f1)
ok "node v$(node --version | tr -d v)  npm v$(npm --version)"
[[ $NODE_VER -ge 18 ]] || warn "Node < 18 — deploy-ui.sh requires >= 18. Consider NodeSource PPA."

# Set hostname
if [[ "$(hostname)" != "adapress" ]]; then
  sudo hostnamectl set-hostname adapress
  ok "Hostname set to adapress"
else
  ok "Hostname already adapress"
fi

# Disable unnecessary services
sudo systemctl disable --now snapd 2>/dev/null && ok "snapd disabled" || warn "snapd not present (skipping)"
sudo systemctl disable --now apport 2>/dev/null && ok "apport disabled" || warn "apport not present (skipping)"

# Configure automatic security updates
sudo dpkg-reconfigure -plow unattended-upgrades < /dev/null
ok "Unattended security upgrades configured"

# ── Step 2: NVIDIA driver ──────────────────────────────────────────────────────
step "Step 2/8 — NVIDIA driver install (requires reboot after)"

# Blacklist nouveau
sudo tee /etc/modprobe.d/blacklist-nouveau.conf > /dev/null <<'EOF'
blacklist nouveau
options nouveau modeset=0
EOF
sudo update-initramfs -u -q
ok "Nouveau blacklisted"

# NVIDIA CUDA repo keyring
# Downloaded into a private temporary folder. Reading the whole archive fails on
# a cut-off download.
KEYRING_DEB="cuda-keyring_1.1-1_all.deb"
KEYRING_DIR=$(mktemp -d)
wget -q -O "$KEYRING_DIR/$KEYRING_DEB" \
  "https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2604/x86_64/$KEYRING_DEB" \
  && dpkg-deb --fsys-tarfile "$KEYRING_DIR/$KEYRING_DEB" >/dev/null \
  || fail "Could not download $KEYRING_DEB (failed or incomplete). Run this again"
sudo dpkg -i "$KEYRING_DIR/$KEYRING_DEB"
sudo apt-get update -q
ok "NVIDIA CUDA repo added"

# Install driver (package chosen above).
sudo apt-get install -y -q "$NV_PACKAGE" "$NV_UTILS_PACKAGE"
ok "$NV_PACKAGE installed"

echo ""
echo "  ╔─────────────────────────────────────────────╗"
echo "  │  REBOOT REQUIRED — driver will not load     │"
echo "  │  until nouveau is fully unloaded.           │"
echo "  │                                             │"
echo "  │  sudo reboot                                │"
echo "  │                                             │"
echo "  │  After reboot, re-run:                      │"
echo "  │  bash scripts/deploy-phase02.sh --post-reboot│"
echo "  ╚─────────────────────────────────────────────╝"
echo ""
exit 0

fi  # end pre-reboot block

# ═══════════════════════════════════════════════════════════════════════════════
# POST-REBOOT STEPS (3–8)
# ═══════════════════════════════════════════════════════════════════════════════

# ── Step 3: Verify driver + persistence mode ───────────────────────────────────
step "Step 3/8 — Verify driver & enable persistence mode"

command -v nvidia-smi >/dev/null 2>&1 || fail "nvidia-smi not found — driver not loaded. Check dmesg."
GPU_COUNT=$(nvidia-smi --query-gpu=name --format=csv,noheader | wc -l)
DRIVER_VER=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1)
ok "nvidia-smi: $GPU_COUNT GPUs, driver $DRIVER_VER"
[[ $GPU_COUNT -eq 4 ]] || warn "Expected 4 GPUs, found $GPU_COUNT"

# NVLink link count per GPU (scripts/check-nvlink.sh). Reported only: a link
# that is down does not stop the deploy, as before; it is a warning.
bash "$REPO_ROOT/scripts/check-nvlink.sh" \
  || warn "NVLink: not every expected link is active (see above). Check the bridges, then: bash scripts/check-nvlink.sh"

# Persistence mode via the distro nvidia-persistenced.service plus a drop-in
# forcing --persistence-mode (see scripts/enable-gpu-persistence.sh). Replaces
# the old custom nvidia-persistence.service, which did not run at boot.
bash "$REPO_ROOT/scripts/enable-gpu-persistence.sh" --apply
ok "Persistence mode enabled (nvidia-persistenced.service)"

# ── Step 4: CUDA toolkit ───────────────────────────────────────────────────────
step "Step 4/8 — CUDA toolkit"

sudo apt-get install -y -q cuda-toolkit-12-4
ok "cuda-toolkit-12-4 installed"

# PATH additions (idempotent)
BASHRC="$HOME/.bashrc"
grep -qF 'export PATH=/usr/local/cuda/bin' "$BASHRC" || \
  echo 'export PATH=/usr/local/cuda/bin:$PATH' >> "$BASHRC"
grep -qF 'export LD_LIBRARY_PATH=/usr/local/cuda/lib64' "$BASHRC" || \
  echo 'export LD_LIBRARY_PATH=/usr/local/cuda/lib64:${LD_LIBRARY_PATH:-}' >> "$BASHRC"
export PATH=/usr/local/cuda/bin:$PATH
nvcc --version | head -1 && ok "nvcc available" || warn "nvcc not in PATH yet — re-source .bashrc"

# ── Step 5: Docker + NVIDIA Container Toolkit ─────────────────────────────────
step "Step 5/8 — Docker + NVIDIA Container Toolkit"

if ! command -v docker &>/dev/null; then
  # Downloads here have no total limit: one under 1000 B/s for 60 s is given up on.
  curl -fsSL --connect-timeout 30 --speed-limit 1000 --speed-time 60 https://get.docker.com | sudo sh
  ok "Docker installed"
else
  ok "Docker already installed ($(docker --version | awk '{print $3}' | tr -d ','))"
fi

# Add user to docker group
if ! grep -qw docker <<< "$(groups "$USER")"; then
  sudo usermod -aG docker "$USER"
  warn "Added $USER to docker group — will take effect on next login"
else
  ok "$USER already in docker group"
fi

# NVIDIA Container Toolkit
if ! dpkg -l nvidia-container-toolkit &>/dev/null; then
  # The keyring is replaced only by a complete one (--yes: mktemp made the file).
  TOOLKIT_KEYRING=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  PARTIAL=$(sudo mktemp "$TOOLKIT_KEYRING.XXXXXX")
  curl -fsSL --connect-timeout 30 --speed-limit 1000 --speed-time 60 https://nvidia.github.io/libnvidia-container/gpgkey \
    | sudo gpg --yes --dearmor -o "$PARTIAL" \
    || fail "Could not download the NVIDIA Container Toolkit key. Run this again"
  sudo chmod 0644 "$PARTIAL"   # mktemp makes it 0600, and apt reads it as _apt
  sudo mv -f "$PARTIAL" "$TOOLKIT_KEYRING"
  PARTIAL=""
  # The same for the package list, which must name a repository: an answer without
  # a "deb" line is no list. apt reads only *.list, so not the temporary file.
  TOOLKIT_LIST=/etc/apt/sources.list.d/nvidia-container-toolkit.list
  LIST=$(curl -fsSL --connect-timeout 30 --speed-limit 1000 --speed-time 60 https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list) \
    && [[ $'\n'$LIST == *$'\ndeb https://'* ]] \
    || fail "Could not download the NVIDIA Container Toolkit package list. Run this again"
  PARTIAL=$(sudo mktemp "$TOOLKIT_LIST.XXXXXX")
  sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' <<< "$LIST" \
    | sudo tee "$PARTIAL" > /dev/null
  sudo chmod 0644 "$PARTIAL"
  sudo mv -f "$PARTIAL" "$TOOLKIT_LIST"
  PARTIAL=""
  sudo apt-get update -q
  sudo apt-get install -y -q nvidia-container-toolkit
  ok "nvidia-container-toolkit installed"
else
  ok "nvidia-container-toolkit already installed"
fi

# Docker loads daemon.json when it starts, and a restart stops every running
# container. Whether it has what is in the file is told from the times: a file
# written in or after the second Docker started counts as not loaded, whoever wrote
# it, so an edit by hand or a run that was interrupted is not taken for loaded.
DAEMON_JSON=/etc/docker/daemon.json

# Why the running Docker may not have what is in daemon.json; nothing when it has.
daemon_json_pending() {
  local started written
  started=$(sudo systemctl show docker --property=ExecMainStartTimestamp --value --timestamp=unix) || started=""
  started=${started#@}
  written=$(sudo stat -L -c %Y "$DAEMON_JSON") || written=""
  if [[ ! $started =~ ^[0-9]+$ || ! $written =~ ^[0-9]+$ ]]; then
    echo "cannot tell whether it has loaded $DAEMON_JSON"
  elif (( written >= started )); then
    echo "$DAEMON_JSON was written since it started"
  fi
}
# The runtimes of the running Docker, as JSON. Retried: a busy daemon can fail to
# answer once, and that says nothing about its runtimes.
docker_runtimes() {
  local attempt runtimes
  for attempt in 1 2 3 4 5; do
    if runtimes=$(sudo docker info --format '{{json .Runtimes}}' 2>/dev/null) && [[ $runtimes == '{"'* ]]; then
      echo "$runtimes"
      return 0
    fi
    (( attempt == 5 )) || sleep 2
  done
  return 1
}
same_settings() {   # same_settings <text of daemon.json> <text of daemon.json>
  python3 - "$1" "$2" <<'PYEOF'
import json, sys

def settings(text):
    try:
        return json.loads(text) if text.strip() else {}
    except ValueError:
        return text

sys.exit(settings(sys.argv[1]) != settings(sys.argv[2]))
PYEOF
}
restart_docker() {   # restart_docker <why>
  warn "Restarting Docker: $1. Running containers are stopped (loaded models, training jobs)"
  sleep 1   # so that Docker starts in a later second than the file was written in
  sudo systemctl restart docker
}

# nvidia-ctk writes the file again, in its own format, even when it changes
# nothing. Then the file gets its old time back.
CTK_OLD="" CTK_WRITTEN=""
if sudo test -f "$DAEMON_JSON"; then
  CTK_WRITTEN=$(sudo stat -L -c %Y "$DAEMON_JSON") || fail "Could not read $DAEMON_JSON"
  CTK_OLD=$(sudo cat "$DAEMON_JSON") || fail "Could not read $DAEMON_JSON"
fi
sudo nvidia-ctk runtime configure --runtime=docker
if [[ -n "$CTK_WRITTEN" ]]; then
  CTK_NEW=$(sudo cat "$DAEMON_JSON") || fail "Could not read $DAEMON_JSON"
  if same_settings "$CTK_OLD" "$CTK_NEW"; then
    sudo touch -m -d "@$CTK_WRITTEN" "$DAEMON_JSON"
  fi
fi

if ! sudo systemctl is-active --quiet docker; then
  RESTART_WHY="it is not running"
else
  RESTART_WHY=$(daemon_json_pending)
  if [[ -z "$RESTART_WHY" ]]; then
    RUNTIMES=$(docker_runtimes) \
      || fail "Docker is running but 'sudo docker info' gives no answer, so it was not restarted. See: journalctl -u docker. Then run this again"
    [[ $RUNTIMES == *'"nvidia":'* ]] || RESTART_WHY="it has no nvidia runtime loaded"
  fi
fi
if [[ -n "$RESTART_WHY" ]]; then
  restart_docker "$RESTART_WHY"
  ok "Docker NVIDIA runtime configured"
else
  ok "Docker NVIDIA runtime already configured and loaded (Docker not restarted)"
fi

# Smoke test
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi \
  && ok "Docker GPU access verified" \
  || fail "Docker GPU test failed — check nvidia-container-toolkit config"

# ── Step 6: NCCL config + Docker daemon.json ──────────────────────────────────
step "Step 6/8 — NCCL config & Docker daemon"

sudo mkdir -p /etc/nccl
sudo tee /etc/nccl/nccl.conf > /dev/null <<'EOF'
NCCL_P2P_LEVEL=NVL
NCCL_SHM_DISABLE=0
NCCL_MIN_NCHANNELS=4
EOF
ok "NCCL config written to /etc/nccl/nccl.conf"

# Docker daemon.json: add the nvidia default runtime and the log size limit. The
# toolkit setup above has already created the file, and the owner may have settings
# of their own in it, so missing keys are added and nothing else is changed.
DAEMON_OLD=""
if sudo test -f "$DAEMON_JSON"; then
  DAEMON_OLD=$(sudo cat "$DAEMON_JSON") || fail "Could not read $DAEMON_JSON"
fi
MERGE_RC=0
DAEMON_NEW=$(docker_daemon_merge "$DAEMON_OLD") || MERGE_RC=$?
if [[ $MERGE_RC -eq 3 ]]; then
  ok "Docker daemon.json already configured"
elif [[ $MERGE_RC -ne 0 ]]; then
  fail "$DAEMON_JSON is not valid, so it was left as it is. Correct it and run this again"
else
  sudo mkdir -p /etc/docker
  DAEMON_BACKUP=""
  if [[ -n "$DAEMON_OLD" ]]; then
    DAEMON_BACKUP="$DAEMON_JSON.bak-$(date +%Y%m%d-%H%M%S)"
    sudo cp -p "$DAEMON_JSON" "$DAEMON_BACKUP"
  fi
  sudo tee "$DAEMON_JSON" > /dev/null <<< "$DAEMON_NEW"
  if ! restart_docker "$DAEMON_JSON changed"; then
    # cp -p puts the old time back with the old text.
    if [[ -n "$DAEMON_BACKUP" ]]; then sudo cp -p "$DAEMON_BACKUP" "$DAEMON_JSON"
    else sudo rm -f "$DAEMON_JSON"; fi
    # systemd refuses more starts after several quick failures.
    sudo systemctl reset-failed docker || true
    sudo systemctl restart docker || true
    fail "Docker did not start with the new $DAEMON_JSON, so the old one was put back. See: journalctl -u docker"
  fi
  ok "Docker daemon.json written${DAEMON_BACKUP:+ (previous version: $DAEMON_BACKUP)}"
fi
if NO_LIMIT=$(containers_without_log_limit) && [[ -n "$NO_LIMIT" ]]; then
  warn "$(wc -l <<< "$NO_LIMIT") container(s) have no log size limit. They get it when they are created again:"
  warn "  $(paste -sd' ' <<< "$NO_LIMIT")"
fi

# ── Step 7: NVLink validation script ─────────────────────────────────────────
step "Step 7/8 — NVLink validation script"

sudo mkdir -p /opt/scripts
sudo cp "$REPO_ROOT/configs/drivers/validate-nvlink.py" /opt/scripts/validate-nvlink.py \
  2>/dev/null || \
  sudo tee /opt/scripts/validate-nvlink.py > /dev/null <<'PYEOF'
#!/usr/bin/env python3
"""NVLink bandwidth validation for 4x RTX A5500. Expected pairs: GPU0<->GPU3, GPU1<->GPU2.

Measures one-directional device-to-device copy bandwidth. One A5500 bridge is
4 links x 14.062 GB/s = 56.25 GB/s per direction (112.5 GB/s bidirectional),
so a healthy NVLink pair reads roughly 45-55 GB/s here, while PCIe 4.0 x16
peer copies top out near 25-31 GB/s. NVLINK_MIN_GBPS (default 35) sits between.
Stop GPU workloads first: each probe allocates 2 x 4 GB on the pair under test.

Exit: 0 all NVLink pairs healthy, 1 a pair is below threshold, 2 cannot run.
"""
import os, sys, time
import torch

MIN_GBPS = float(os.environ.get("NVLINK_MIN_GBPS", "35"))

def measure_bw(a, b, gb=4):
    n = int(gb * 1000**3 / 4)   # decimal GB, float32 elements
    src = torch.zeros(n, dtype=torch.float32, device=f'cuda:{a}')
    dst = torch.zeros_like(src, device=f'cuda:{b}')
    def sync():
        # The copy is enqueued on the source device's stream; synchronize()
        # without an argument only waits on the *current* device (cuda:0).
        torch.cuda.synchronize(a)
        torch.cuda.synchronize(b)
    for _ in range(3): dst.copy_(src)
    sync()
    t = time.perf_counter()
    for _ in range(10): dst.copy_(src)
    sync()
    return gb / ((time.perf_counter() - t) / 10)

NVLINK_PAIRS = [(0, 3), (3, 0), (1, 2), (2, 1)]
PCIE_PAIRS   = [(0, 1), (1, 0), (2, 3), (3, 2)]
if not torch.cuda.is_available() or torch.cuda.device_count() < 4:
    found = torch.cuda.device_count() if torch.cuda.is_available() else 0
    print(f"ERROR: expected 4 CUDA GPUs, found {found}", file=sys.stderr)
    sys.exit(2)
print(f"GPU count: {torch.cuda.device_count()}  (NVLink threshold {MIN_GBPS:g} GB/s)\n")
all_pass = True
try:
    for a, b in NVLINK_PAIRS:
        if not torch.cuda.can_device_access_peer(a, b):
            print(f"GPU{a}→GPU{b}: peer access unavailable  ✗ (check bridge / P2P)")
            all_pass = False
            continue
        bw = measure_bw(a, b)
        ok = bw > MIN_GBPS
        print(f"GPU{a}→GPU{b}: {bw:6.1f} GB/s  {'✓ NVLINK' if ok else '✗ PCIe (check bridge!)'}")
        if not ok: all_pass = False
    print()
    for a, b in PCIE_PAIRS:
        bw = measure_bw(a, b)
        print(f"GPU{a}→GPU{b}: {bw:6.1f} GB/s  (PCIe expected)")
except RuntimeError as e:   # e.g. CUDA OOM because a loadout still holds the GPUs
    print(f"ERROR: {e}", file=sys.stderr)
    sys.exit(2)
print(f"\nResult: {'ALL NVLINK PAIRS HEALTHY' if all_pass else 'WARNING: CHECK NVLINK BRIDGES'}")
sys.exit(0 if all_pass else 1)
PYEOF
sudo chmod +x /opt/scripts/validate-nvlink.py
ok "NVLink validation script at /opt/scripts/validate-nvlink.py"

# ── Step 8: Storage layout ─────────────────────────────────────────────────────
step "Step 8/8 — Storage layout"

# Never chown -R here: a re-run on a deployed host would take the service data
# under /data (PostgreSQL, Authentik, MinIO, Qdrant, ...) away from its
# container user. Only /data itself and the directories this run creates change
# owner; an existing directory below /data is left as it is.
sudo mkdir -p /data
sudo chown "$USER:$USER" /data
# Parents come before their children, so each new one gets its owner too.
for dir in \
  /data/models \
  /data/models/vllm \
  /data/models/comfyui \
  /data/models/comfyui/checkpoints \
  /data/models/comfyui/loras \
  /data/models/comfyui/vae \
  /data/models/comfyui/upscale_models \
  /data/checkpoints \
  /data/datasets \
  /data/outputs \
  /data/outputs/comfyui \
  /data/outputs/upscaled \
  /data/backups \
  /data/config \
  /data/n8n-files \
  /data/openhands; do
  if ! sudo test -d "$dir"; then
    sudo mkdir -p "$dir"
    sudo chown "$USER:$USER" "$dir"
  fi
done
ok "Storage layout created under /data"

# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo "╔══════════════════════════════════════════════════╗"
echo "║           Phase 02 complete                      ║"
echo "╚══════════════════════════════════════════════════╝"
echo ""
echo "  Validation checklist:"
echo "    nvidia-smi                          → 4x RTX A5500, driver 580+"
echo "    nvidia-smi topo -m                  → NV4 on GPU0↔GPU3, GPU1↔GPU2"
echo "    python3 /opt/scripts/validate-nvlink.py  → all NVLink pairs > 35 GB/s (bridge = 56.25 GB/s per direction)"
echo "    docker run --gpus all nvidia/cuda:... nvidia-smi"
echo "    node --version                      → v22+"
echo "    npm --version                       → 10+"
echo ""
echo "  Next: bash scripts/deploy-phase03.sh"
echo ""
