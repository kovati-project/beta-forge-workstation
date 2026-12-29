# KOVATI OS — Component Spec 11
## First-Boot Wizard
*Hardware probe · profile recommendation · secret generation · network setup · stack provisioning · validation · handoff*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/` (router in `ui/src/App.jsx`, `ui/src/pages/Setup.jsx`, `ui/src/components/setup/`, `ui/src/components/FirstRunGate.jsx` and `ui/src/utils/setupAPI.js`) and the loadout-manager routes in `loadout-manager/api/setup.py`. Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written.

All seven steps and every route in section 12 exist. What changed is mostly what the steps do: secrets are generated only where `docker/.env` has none, the network step is a Caddy choice plus a WireGuard key, validation checks the running stack instead of starting it, and setup is marked complete when the last step opens.

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 1. Purpose | 2 | 0 | 0 | 0 |
| 2. Wizard Steps | 1 | 1 | 0 | 0 |
| 3. Step 1 — Hardware Probe | 4 | 0 | 1 | 0 |
| 4. Step 2 — Profile Recommendation | 0 | 2 | 0 | 0 |
| 5. Step 3 — Secret Generation | 2 | 1 | 0 | 0 |
| 6. Step 4 — Network Setup | 0 | 3 | 0 | 0 |
| 7. Step 5 — Stack Provisioner | 1 | 2 | 1 | 0 |
| 8. Step 6 — Validation Suite | 1 | 2 | 0 | 0 |
| 9. Step 7 — Handoff | 0 | 3 | 0 | 0 |
| 10. Wizard State Persistence | 1 | 0 | 0 | 0 |
| 11. Re-Run from Settings | 1 | 1 | 0 | 0 |
| 12. API Endpoints | 8 | 0 | 0 | 0 |
| **Total** | 21 | 15 | 2 | 0 |

Not built:
- "Skip (CPU-only mode)" when the GPU probe fails (only Retry): no issue.
- Offline / air-gap mode (`KOVATI_AIR_GAP`, checking the local image cache instead of pulling): no issue.

---

## 1. Purpose

The First-Boot Wizard is a one-time setup flow that runs when KOVATI OS boots for the first time on a new machine (or when the wizard is explicitly re-run from Settings). It transforms a bare OS installation into a fully operational AI stack.

The wizard is the primary "wow moment" for the distro product: an operator with a fresh machine should go from boot to a working multi-GPU AI stack in under 60 minutes, guided by this UI.

It runs at the `/setup` route, which renders **outside** the main Shell (no sidebar, no topbar). After successful completion, it redirects to `/#/dashboard`. **[Built]** `/setup` route outside the Shell in `ui/src/App.jsx` **[Built]** `ui/src/components/FirstRunGate.jsx` sends a new install to `/setup` once per session, and an already complete setup redirects to the dashboard

---

## 2. Wizard Steps

```
[1 Hardware] ─── [2 Profile] ─── [3 Secrets] ─── [4 Network] ─── [5 Stack] ─── [6 Validate] ─── [7 Handoff]
```

Progress bar at top. Steps cannot be skipped. Completed steps show a green checkmark. Current step is highlighted in cyan. Failed steps show a red cross with retry option. **[Built]** `ui/src/components/setup/ProgressBar.jsx` (steps named Hardware, Loadout, Secrets, Network, Provision, Validate, Complete) **[Changed]** the bar has no failed state; each step shows its own error with Retry or Re-run

---

## 3. Step 1 — Hardware Probe

**Backend call:** `POST /api/setup/probe`

The backend runs:
```python
# api/setup.py
def probe_hardware():
    gpus = []
    pynvml.nvmlInit()
    count = pynvml.nvmlDeviceGetCount()
    for i in range(count):
        handle = pynvml.nvmlDeviceGetHandleByIndex(i)
        name = pynvml.nvmlDeviceGetName(handle).decode()
        mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
        pci = pynvml.nvmlDeviceGetPciInfo(handle)
        gpus.append({
            "index": i,
            "name": name,
            "vram_gb": mem.total / 1e9,
            "bus_id": hex(pci.bus),
        })

    # NVLink topology detection
    nvlink_pairs = _detect_nvlink_pairs(gpus)

    return {
        "cpu": {
            "model": _read_cpu_model(),
            "cores": os.cpu_count(),
            "ram_gb": psutil.virtual_memory().total / 1e9
        },
        "gpus": gpus,
        "nvlink_pairs": nvlink_pairs,
        "total_vram_gb": sum(g["vram_gb"] for g in gpus),
        "storage": {
            "data_path": "/data",
            "total_gb": shutil.disk_usage("/data").total / 1e9,
            "free_gb": shutil.disk_usage("/data").free / 1e9,
        }
    }
```
**[Built]** `POST /api/setup/probe` in `loadout-manager/api/setup.py` (also reports physical cores and threads separately)

### NVLink Pair Detection

```python
def _detect_nvlink_pairs():
    # Run: nvidia-smi nvlink --status
    # Parse P2P topology matrix to find bidirectional NVLink connections
    # Returns: [[gpu_a, gpu_b], ...]
    result = subprocess.run(["nvidia-smi", "topo", "-m"], capture_output=True, text=True)
    # Parse NV# entries in the matrix
```
**[Built]** parses `nvidia-smi topo -m`

### UI Display

```
┌─────────────────────────────────────────────────────────────────┐
│ Step 1: Hardware Detection                                      │
│                                                                 │
│  ● Detecting GPU configuration...                              │
│                                                                 │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │  CPU    AMD Threadripper Pro 5955WX · 32c/64t · 512 GB  │  │
│  │  GPU 0  RTX A5500 · 24 GB · bus 0x21                    │  │
│  │  GPU 1  RTX A5500 · 24 GB · bus 0x22                    │  │
│  │  GPU 2  RTX A5500 · 24 GB · bus 0x41                    │  │
│  │  GPU 3  RTX A5500 · 24 GB · bus 0x43                    │  │
│  │                                                          │  │
│  │  NVLink  GPU 0 ↔ GPU 3 (Bridge A · 56.25 GB/s)          │  │
│  │          GPU 1 ↔ GPU 2 (Bridge B · 56.25 GB/s)          │  │
│  │                                                          │  │
│  │  Storage  /data/ · 20 TB total · 18.2 TB free           │  │
│  └──────────────────────────────────────────────────────────┘  │
│                                                                 │
│  ✓ Hardware detected successfully                              │
│                                                                 │
│                                              [Next: Profile →]  │
└─────────────────────────────────────────────────────────────────┘
```
**[Built]** `ui/src/components/setup/Step1Hardware.jsx` (no PCI bus ids or bridge names shown)

**Error case:** If `pynvml` fails (e.g., NVIDIA drivers not installed):
```
⚠ GPU detection failed: NVML library not found.
  Ensure NVIDIA drivers ≥ 525 are installed.
  [Retry] [Skip (CPU-only mode)]
```
**[Built]** Retry **[Not built]** Skip (CPU-only mode), no issue

---

## 4. Step 2 — Profile Recommendation

**Backend call:** `POST /api/setup/recommend` with hardware probe results. **[Changed]** the recommendation is the first of `inference-4gpu` (the default stack since Ollama was replaced, 96ac9592), `inference-pair-a` and `inference-pair-b` whose GPUs were all found and are large enough, else `idle`. There is no `dual-stack` or `inference-small` recommendation

- **GPUs:** as `profiles.yaml` lists them (`exclusive_gpus` and `gpu_assignment`), without the services in `DISABLED_SERVICES`, as activation checks them. Pair A needs GPU 1 for `vllm-embed`, unless that is listed there. With GPUs of the needed size numbered from 0, four or more get `inference-4gpu`, three get `inference-pair-b`, one or two get `idle`.
- **Model server:** a loadout whose vLLM model server is listed in `DISABLED_SERVICES` is not recommended, as it would start without a model (`vllm-embed` and `whisper` are not such a server).
- **Memory:** each of the loadout's `exclusive_gpus` needs an even share of `vram_required_gb`, less `LOADOUT_VRAM_RESERVE_GB_PER_GPU` (default 0.5): 22 GiB per card for `inference-4gpu`, 21.5 GiB for a pair. Per card, not summed. This is stricter than activation, which asks a vLLM card only for a share of its own size, so a loadout flagged here can still be picked and may pass activation. A card whose memory the report does not give is not refused; the answer's `reason` says it was not checked.

The answer's `missing_gpus` lists the GPUs each loadout lacks and `short_memory` the cards too small for the three above; step 2 says both on the cards.

```python
def recommend_profile(hardware: HardwareProbe) -> str:
    n_gpus = len(hardware.gpus)
    has_nvlink = len(hardware.nvlink_pairs) > 0
    total_vram = hardware.total_vram_gb

    if n_gpus == 4 and has_nvlink and total_vram >= 96:
        return "dual-stack"       # 4× GPU with NVLink — full capability
    elif n_gpus == 4 and not has_nvlink:
        return "inference-4gpu"   # 4× GPU, no NVLink → TP=4
    elif n_gpus == 2 and has_nvlink:
        return "inference-pair-a" # 2-GPU NVLink pair
    elif n_gpus == 2:
        return "inference-pair-b"
    elif n_gpus == 1:
        return "inference-small"
    else:
        return "inference-small"  # fallback
```

### UI Display

```
┌─────────────────────────────────────────────────────────────────┐
│ Step 2: Recommended Profile                                     │
│                                                                 │
│  Based on your hardware (4× RTX A5500 · 96 GB NVLink mesh),    │
│  we recommend:                                                  │
│                                                                 │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │  ★  dual-stack                                          │  │
│  │     Two simultaneous 32B models · all GPUs              │  │
│  │     GPU 0+3 (Bridge A) + GPU 1+2 (Bridge B)             │  │
│  │     vllm-pair-a + vllm-pair-b · 96 GB VRAM              │  │
│  └──────────────────────────────────────────────────────────┘  │
│                                                                 │
│  [Change Profile]  ← shows all 8 profiles with compatibility    │
│                                                                 │
│  This profile will be activated after stack provisioning.       │
│                                                                 │
│                                              [Next: Secrets →]  │
└─────────────────────────────────────────────────────────────────┘
```
**[Changed]** `ui/src/components/setup/Step2Profile.jsx` lists the loadouts as radio cards with the recommended one starred, instead of a Change Profile button; the chosen one is offered to start in Step 7, not started after provisioning

---

## 5. Step 3 — Secret Generation

**Backend call:** `POST /api/setup/generate-secrets`

Generates 14 cryptographically random secrets and writes to `docker/.env`. **[Changed]** generates only the secrets (`GENERATED_SECRETS` in `loadout-manager/config.py`) that `docker/.env` does not have yet, keeps every existing value, and returns only the new values, once

```python
import secrets as pysecrets

SECRET_KEYS = [
    "POSTGRES_PASSWORD",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_SALT",
    "MINIO_ROOT_PASSWORD",
    "MINIO_SECRET_KEY",
    "AUTHENTIK_SECRET_KEY",
    "AUTHENTIK_BOOTSTRAP_PASSWORD",
    "N8N_ENCRYPTION_KEY",
    "DIFY_SECRET_KEY",
    "GRAFANA_ADMIN_PASSWORD",
    "OPEN_WEBUI_SECRET_KEY",
    "SEARXNG_SECRET_KEY",
    "CADDY_API_KEY",
    "KOVATI_INTERNAL_TOKEN",
]

def generate_secrets():
    values = {k: pysecrets.token_urlsafe(32) for k in SECRET_KEYS}
    _write_env_file(values)
    return {"keys": list(values.keys())}  # Never return values in API response
```

### UI Display

```
┌─────────────────────────────────────────────────────────────────┐
│ Step 3: Secret Generation                                       │
│                                                                 │
│  14 cryptographic secrets will be generated and written to      │
│  docker/.env. This file is gitignored and stays on this machine.│
│                                                                 │
│  ┌ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┐   │
│    POSTGRES_PASSWORD     ██████████████████████████████       │
│    LANGFUSE_SECRET_KEY   ██████████████████████████████       │
│    MINIO_ROOT_PASSWORD   ██████████████████████████████       │
│    ... (+11 more)                                              │
│  └ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┘   │
│                                                                 │
│  ⚠ Secret values are shown only here and never again.          │
│     Download a backup copy before continuing.                   │
│                                                                 │
│  [⬇ Download New Secrets]                                      │
│                                                                 │
│  □ I have saved a secure backup of my secrets                  │
│                                                                 │
│                                              [Next: Network →]  │
└─────────────────────────────────────────────────────────────────┘
```

**The only time secret values are exposed:** In this step, after generation. They are shown once (redacted by default, with a "Reveal All" button). Download creates a `.env` file for secure offline storage. **[Built]** `ui/src/components/setup/Step3Secrets.jsx`

**Checkbox must be checked to advance.** **[Built]**

---

## 6. Step 4 — Network Setup

**Backend calls:** `POST /api/setup/network`

```
┌─────────────────────────────────────────────────────────────────┐
│ Step 4: Network Configuration                                   │
│                                                                 │
│  Jumpbox / reverse proxy IP                                     │
│  [10.0.0.1________________]                                     │
│                                                                 │
│  This machine's LAN IP (detected):                              │
│  eth0 · 10.0.0.5 (10GbE) ← primary                             │
│  eth1 · 192.168.1.100 (1GbE) ← management/BMC                  │
│                                                                 │
│  WireGuard VPN                                                  │
│  ○ Skip (LAN-only access)                                       │
│  ● Generate WireGuard keypair                                   │
│                                                                 │
│  [Generate Keypair]                                             │
│  Public key:  abc123...xyz789    [Copy]                         │
│  Add this to your WireGuard server's [Peer] config.             │
│                                                                 │
│  Caddy reverse proxy:                                           │
│  ● Enable (recommended for external access)                     │
│  ○ Skip (direct port access only)                               │
│                                                                 │
│                                               [Next: Stack →]   │
└─────────────────────────────────────────────────────────────────┘
```
**[Changed]** `ui/src/components/setup/Step4Network.jsx` asks only whether to enable Caddy. There is no jumpbox IP field (the setting was removed, #218), no LAN interface list and no skip choice for WireGuard: the key pair is always made and the public key shown with Copy.

**WireGuard keypair generation:**
```python
subprocess.run(["wg", "genkey"], capture_output=True)  → private key
subprocess.run(["wg", "pubkey"], input=private_key)    → public key
```

Keys written to `/etc/wireguard/wg0.conf`. Public key displayed to operator for peer config. **[Changed]** the private key is kept under the loadout-manager's data directory (an existing key is reused), not in `wg0.conf`

**Network config stored in `docker/.env`:**
```
JUMPBOX_IP=10.0.0.1
KOVATI_OS_LAN_IP=10.0.0.5
CADDY_ENABLED=true
```
**[Changed]** `CADDY_ENABLED` is written; `JUMPBOX_IP` was removed (#218); `KOVATI_OS_LAN_IP` is written only when the request names `lan_ip`, which the UI does not send

---

## 7. Step 5 — Stack Provisioner

**Backend call:** `POST /api/setup/provision` (SSE stream)

Pulls all container images in dependency order (based on `start-all.sh` boot sequence). Does not start services yet — only pulls images. **[Built]** `POST /api/setup/provision` pulls only, as a job that goes on if the page is left (`GET /api/setup/provision/job`)

```
┌─────────────────────────────────────────────────────────────────┐
│ Step 5: Stack Provisioning                                      │
│                                                                 │
│  Pulling container images (~15–40 GB depending on models)...    │
│                                                                 │
│  [████████████████████░░░░░░░░░░░░] 14 / 23 images             │
│                                                                 │
│  ✓ postgres:16                          1.2 GB                 │
│  ✓ redis:7-alpine                        42 MB                 │
│  ✓ minio/minio:latest                   180 MB                 │
│  ✓ langfuse/langfuse:latest             620 MB                 │
│  ⟳ vllm/vllm-openai:v0.9.1         ... 4.3 GB / 4.3 GB ✓     │
│  ↓ ollama/ollama:latest                 [████████░░] 60%       │
│  ○ ghcr.io/open-webui/open-webui        (pending)              │
│  ...                                                            │
│                                                                 │
│  Elapsed: 12m 34s    Estimated remaining: ~18 min              │
└─────────────────────────────────────────────────────────────────┘
```
**[Changed]** `ui/src/components/setup/Step5Provision.jsx` shows a percent bar by compose file and the output lines; no per-image sizes, elapsed or remaining time

**Pull order (dependency groups, pulled in parallel within group):** **[Changed]** one `docker compose pull` per compose file, one after another in a fixed order

1. Infrastructure: postgres, redis
2. Storage: minio, qdrant
3. Observability: prometheus, grafana, node-exporter, dcgm-exporter, cadvisor
4. Auth: authentik
5. Agentic: n8n, dify, openhands, mcp-*
6. UI: open-webui, searxng, langfuse
7. Voice: whisper, piper
8. Inference: ollama, vllm (largest, pulled last)

**Offline/air-gap mode:** If `KOVATI_AIR_GAP=true`, skip this step and verify local image cache instead. **[Not built]** no issue

---

## 8. Step 6 — Validation Suite

**Backend call:** `POST /api/setup/validate` (SSE stream)

Starts all services in the recommended profile and runs smoke tests. **[Changed]** starts nothing: checks that every generated secret is set and that every default service of the core stacks is running and healthy; no per-port smoke tests or GPU VRAM check

```
┌─────────────────────────────────────────────────────────────────┐
│ Step 6: Stack Validation                                        │
│                                                                 │
│  Starting services and running health checks...                │
│                                                                 │
│  ✓ PostgreSQL        :5432   CREATE DATABASE ok                │
│  ✓ Redis             :6379   PING ok                            │
│  ✓ MinIO             :9000   Bucket listing ok                  │
│  ✓ Qdrant            :6333   /healthz → 200 ok                  │
│  ✓ Authentik         :9080   /api/v3/root/config/ → 200         │
│  ✓ n8n               :5678   /healthz → 200                     │
│  ✓ Prometheus        :9091   /api/v1/query → 200                │
│  ✓ Grafana           :3001   /api/health → 200                  │
│  ⟳ Ollama            :11434  Loading model... (45s)            │
│  ✓ Open WebUI        :3000   /health → 200                      │
│  ✓ vLLM Pair A       :8000   /v1/models → [{name:qwen2.5-32b}] │
│                                                                 │
│  GPU VRAM check:                                                │
│  ✓ GPU 0: 21.4 GB used / 24 GB (vllm-pair-a loaded)            │
│  ✓ GPU 3: 19.8 GB used / 24 GB (vllm-pair-a loaded)            │
│                                                                 │
│  23 / 25 checks passing  ●●●●●●●●●●●●●●●●●●●●●●●○○            │
│                                                                 │
│  ⚠ 2 checks pending (Ollama model load in progress)            │
│                                                                 │
│                                      [Retry Failed] [Continue →]│
└─────────────────────────────────────────────────────────────────┘
```
**[Built]** `ui/src/components/setup/Step6Validate.jsx`: check lines, "passed / total" and dots

**Validation checks** (from `healthcheck.sh`):

```python
HEALTH_CHECKS = [
    {"name": "PostgreSQL", "port": 5432, "method": "tcp"},
    {"name": "MinIO", "url": "http://localhost:9000/minio/health/live"},
    {"name": "Qdrant", "url": "http://localhost:6333/healthz"},
    {"name": "Ollama", "url": "http://localhost:11434/api/tags"},
    {"name": "vLLM Pair A", "url": "http://localhost:8000/v1/models"},
    {"name": "Open WebUI", "url": "http://localhost:3000/health"},
    {"name": "n8n", "url": "http://localhost:5678/healthz"},
    {"name": "Prometheus", "url": "http://localhost:9091/-/healthy"},
    {"name": "Grafana", "url": "http://localhost:3001/api/health"},
    {"name": "Authentik", "url": "http://localhost:9080/api/v3/root/config/"},
    {"name": "GPU VRAM", "method": "pynvml"},
    # ... 25 total
]
```

**Continue button** enabled when ≥22/25 checks pass (allows for optional services that may not be configured yet). **[Changed]** Next is offered only when every check passes; otherwise Re-run checks

---

## 9. Step 7 — Handoff

```
┌─────────────────────────────────────────────────────────────────┐
│                                                                 │
│  ✓  KOVATI OS is ready.                                         │
│                                                                 │
│  Active profile: dual-stack                                     │
│  23 services running · 2 idle · 0 errors                        │
│                                                                 │
│  Access your services:                                          │
│  Chat UI:    http://10.0.0.5:3000   (Open WebUI)               │
│  Control:    http://10.0.0.5:8800   (this dashboard)           │
│  Monitoring: http://10.0.0.5:3001   (Grafana)                  │
│                                                                 │
│  MCP servers ready for Claude Desktop:                          │
│  [Export claude_desktop_config.json]                            │
│                                                                 │
│  Setup completed at 2026-06-05 14:22:47                         │
│                                                                 │
│                             [Go to Dashboard →]                  │
└─────────────────────────────────────────────────────────────────┘
```
**[Changed]** `ui/src/components/setup/Step7Handoff.jsx` shows the active loadout from `/status` and offers to start the one chosen in Step 2, with links to Open WebUI, Grafana and the Dashboard; no service counts or completion time

**[Changed]** the MCP config export (now for Claude Code, not Claude Desktop) is on Expose > MCP servers (`ui/src/components/MCPServersSection.jsx`), not in the wizard

**"Go to Dashboard"** → writes a `setup_complete` flag to a local file (`/data/loadout-manager/.kovati-setup-complete`, the persisted directory; an older `/data/.kovati-setup-complete` is still honoured) → redirects to `/#/dashboard`. The flag prevents the wizard from running again on next boot; re-run requires deletion of this file or the Settings > Re-run button. **[Changed]** The flag is written by `POST /api/setup/complete` when Step 7 opens, before Go to Dashboard

---

## 10. Wizard State Persistence

Wizard step state is kept in `sessionStorage` (not `localStorage`) so a browser refresh doesn't restart the wizard from step 1. Each step's result is saved: **[Built]** `ui/src/components/setup/SetupWizard.jsx` (`setup_step`, `setup_data` without secret values, `setup_completed`)

```js
sessionStorage.setItem('setup_hardware', JSON.stringify(hardwareProbe));
sessionStorage.setItem('setup_profile', selectedProfile);
sessionStorage.setItem('setup_step', currentStep);
```

---

## 11. Re-Run from Settings

When triggered from Settings → "Re-run First-Boot Wizard":
1. Admin confirmation dialog
2. `DELETE /api/setup/completion-flag` (removes `.kovati-setup-complete`)
3. Navigate to `/setup` **[Built]** steps 1 to 3, `ui/src/components/PlatformSetupSection.jsx`
4. Wizard detects existing `.env` — shows warning: "Secrets already exist. Re-generating will invalidate existing service data."
5. Step 3 (Secrets) shows: "Regenerate" vs "Keep Existing" option **[Changed]** steps 4 and 5: no warning and no choice; Step 3 always keeps existing secrets and says how many were new

---

## 12. API Endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/api/setup/probe` | POST | Hardware detection **[Built]** |
| `/api/setup/recommend` | POST | Profile recommendation **[Built]** |
| `/api/setup/generate-secrets` | POST | Generate + write .env **[Built]** |
| `/api/setup/network` | POST | Write network config + WireGuard keygen **[Built]** |
| `/api/setup/provision` | POST (SSE) | Pull container images **[Built]** |
| `/api/setup/validate` | POST (SSE) | Start services + health checks **[Built]** health checks only |
| `/api/setup/status` | GET | Is setup complete? **[Built]** |
| `/api/setup/completion-flag` | DELETE | Re-run trigger from Settings **[Built]** (also added: `POST /api/setup/complete`, `GET /api/setup/provision/job`) |
