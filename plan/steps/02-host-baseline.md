# Phase 02 — Host OS & Driver Baseline
[← Jumpbox & Networking](01-jumpbox-networking.md) | [Next: Text Inference →](03-inference-text.md)

> Checked 2026-12-25 against `main` at `79c861c`. [`scripts/deploy-phase02.sh`](../../scripts/deploy-phase02.sh) runs these steps (once before the reboot, then with `--post-reboot`); [plan/deployment/phase02-host-baseline.md](../deployment/phase02-host-baseline.md) records the deployed values.

---

## Objective
Establish a clean, reproducible Ubuntu host with verified NVIDIA drivers, CUDA toolkit, Docker with GPU runtime, and confirmed NVLink topology. Everything else builds on this.

---

## Prerequisites
- Ubuntu 26.04 LTS Server (minimal install recommended — no desktop)
- Physical or BMC console access during driver install
- The workstation reachable over its 10GbE interface (`10.10.10.2`); no jumpbox is needed

---

## Step 1 — Base OS Hardening

```bash
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y \
  build-essential git curl wget htop nvtop \
  net-tools iperf3 pciutils lshw \
  python3 python3-pip python3-venv \
  nodejs npm \
  tmux vim jq unzip

# Set hostname
sudo hostnamectl set-hostname adapress

# Disable unnecessary services
sudo systemctl disable --now snapd
sudo systemctl disable --now apport

# Configure automatic security updates only
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades
```

---

## Step 2 — NVIDIA Driver Installation

```bash
# From a checkout of the repository. Blacklists nouveau, adds the NVIDIA package
# repository, installs the driver (595; DRIVER_VERSION=<n> overrides, 580
# minimum) and offers to reboot.
bash configs/drivers/install-nvidia.sh
```

Do not `apt install nvidia-driver-<n>` by hand: that package has the proprietary
kernel modules, replaces an installed `-open` driver, and does not work with
Blackwell and newer GPUs. The script keeps the installed flavour and picks open
where the GPUs need it (`DRIVER_FLAVOUR=open|proprietary` overrides). It does not
downgrade a newer installed branch unless `DRIVER_VERSION` asks for it.

After reboot:

```bash
# Verify driver
nvidia-smi

# Expected output includes:
# Driver Version: 595.x.x
# CUDA Version: 13.x
# 4x NVIDIA RTX A5500 listed

# Verify NVLink
nvidia-smi nvlink --status -i 0
nvidia-smi nvlink --status -i 1
nvidia-smi nvlink --status -i 2
nvidia-smi nvlink --status -i 3
# All should show 4 links at 14.062 GB/s

# Verify topology
nvidia-smi topo -m
```

---

## Step 3 — Enable GPU Persistence Mode

Keeps the GPU initialized between workloads — eliminates cold-start latency and prevents driver state loss between container restarts.

```bash
# nvidia-persistenced with a drop-in forcing --persistence-mode (idempotent)
bash scripts/enable-gpu-persistence.sh          # dry run
bash scripts/enable-gpu-persistence.sh --apply
```

---

## Step 4 — CUDA Toolkit

```bash
sudo apt install -y cuda-toolkit-12-4

# Add to PATH
echo 'export PATH=/usr/local/cuda/bin:$PATH' >> ~/.bashrc
echo 'export LD_LIBRARY_PATH=/usr/local/cuda/lib64:$LD_LIBRARY_PATH' >> ~/.bashrc
source ~/.bashrc

# Verify
nvcc --version
```

---

## Step 5 — Docker with NVIDIA Container Runtime

```bash
# Install Docker
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER

# Install NVIDIA Container Toolkit
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt update && sudo apt install -y nvidia-container-toolkit

# Configure Docker runtime
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker

# Verify GPU access in Docker
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
```

---

## Step 6 — NCCL Configuration

NCCL governs GPU-to-GPU communication in multi-GPU training and inference. Tuning it for your NVLink topology significantly improves all-reduce performance.

```bash
# Create system-wide NCCL config
sudo mkdir -p /etc/nccl
cat <<EOF | sudo tee /etc/nccl/nccl.conf
# Prefer NVLink for P2P transfers
NCCL_P2P_LEVEL=NVL
# Enable shared memory for same-node transfers
NCCL_SHM_DISABLE=0
# Use all available NVLink bandwidth
NCCL_MIN_NCHANNELS=4
# Dump topology for debugging (disable in production)
# NCCL_TOPO_DUMP_FILE=/tmp/nccl_topo.xml
EOF

# Docker daemon settings. This writes the whole file: if daemon.json already exists,
# merge these keys into it instead (deploy-phase02.sh writes it only when it has no default-runtime)
sudo mkdir -p /etc/docker
cat <<EOF | sudo tee /etc/docker/daemon.json
{
  "default-runtime": "nvidia",
  "runtimes": {
    "nvidia": {
      "path": "nvidia-container-runtime",
      "runtimeArgs": []
    }
  },
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "100m",
    "max-file": "3"
  }
}
EOF

sudo systemctl restart docker
```

---

## Step 7 — NVLink Validation Script

`bash scripts/deploy-phase02.sh --post-reboot` installs `/opt/scripts/validate-nvlink.py` (its step 7 carries the script). It measures both directions of each NVLink pair, one at a time, and passes one above 35 GB/s (`NVLINK_MIN_GBPS` overrides): one A5500 bridge gives 56.25 GB/s per direction, PCIe 4.0 x16 peer copies about 25-31 GB/s. It needs PyTorch and all four GPUs free.

```bash
python3 /opt/scripts/validate-nvlink.py
```

---

## Step 8 — Storage Layout

```bash
# Recommended mount structure for AI workloads
# Adjust to your actual drive layout

# Fast NVMe for active models
sudo mkdir -p /data/models      # active model weights
sudo mkdir -p /data/checkpoints # training checkpoints
sudo mkdir -p /data/datasets    # training datasets
```

Leave Docker's data root at its default. `deploy-phase02.sh` does not move it, and its step 8 runs `chown -R` over all of `/data`, so a data root under `/data` would have its ownership rewritten.

---

## Validation Checklist

- [ ] `nvidia-smi` shows all 4x RTX A5500, driver 580+
- [ ] `nvidia-smi nvlink --status -i [0-3]` shows 4 active links per GPU (`bash scripts/check-nvlink.sh` checks all four and exits 0)
- [ ] `nvidia-smi topo -m` shows NV4 on GPU0↔GPU3 and GPU1↔GPU2
- [ ] `validate-nvlink.py` passes — all NVLink pairs >35 GB/s
- [ ] `docker run --gpus all nvidia/cuda:... nvidia-smi` works
- [ ] Persistence mode enabled and survives reboot
- [ ] NCCL config in place
- [ ] Storage mounts confirmed

---

## Notes
- Do not install a desktop environment — it wastes VRAM (the display server allocates from GPU0 by default)
- If a display is needed for local access, use `nvidia-smi` to verify no FB memory is consumed by Xorg
- Driver 580 is the minimum (`configs/drivers/install-nvidia.sh`): the pinned vLLM image is built on CUDA 13.0
- Keep `/data/models` on NVMe — model load time from spinning disk is painful at 70B+ parameter sizes
