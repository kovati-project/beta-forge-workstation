# Phase 04 — Image Inference

**Services:** ComfyUI (`:8188`), Rembg (`:8190`), both loopback only. Real-ESRGAN is not a service: its model is used by ComfyUI's upscale nodes  
**Compose file:** `docker/compose.studio.yml`  
**Scripts:** `setup-storage-phase04.sh`, `deploy-phase04.sh`, `validate-phase04.sh`

---

## Prerequisites

- [ ] Phase 02 complete (driver, CUDA, Docker verified)
- [ ] The external Docker network `ai-workstation` exists (`compose.studio.yml` needs it; `deploy-all.sh` and `deploy-phase06.sh` create it, `deploy-phase04.sh` does not). On the workstation: `docker network inspect ai-workstation >/dev/null 2>&1 || docker network create ai-workstation`
- [ ] The workstation checkout `~/share/src/beta-workstation` is up to date (`git pull --ff-only`)

Phase 04 can run before, after, or in parallel with Phase 03. They use separate services and do not block each other. However, ComfyUI and vLLM both use GPU0, which is why only a loadout starts ComfyUI.

**Browser steps that use `https://*.ai.local` need phase 13 first.** Only `deploy-phase13.sh` deploys Caddy, which serves those names. Do those steps after phase 13, once the client resolves the names and trusts Caddy's root CA and the Authentik forward-auth provider is in domain-level mode (no script sets that): [caddy-subpaths.md, "One-time host steps"](../../docs/runbooks/caddy-subpaths.md#one-time-host-steps) and [authentik-https.md](../../docs/runbooks/authentik-https.md).

---

## Step 1 — Create Storage Layout

```bash
ssh kasemo@10.10.10.2 "bash ~/share/src/beta-workstation/scripts/setup-storage-phase04.sh"
```

Creates:
- `/data/models/comfyui/{checkpoints,loras,vae,controlnet,embeddings,upscale_models}`
- `/data/models/invokeai`
- `/data/outputs/{comfyui,invokeai,upscaled,rembg}`

---

## Step 2 — Start Services + Install ComfyUI Manager

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/deploy-phase04.sh"
```

Starts Rembg (CPU). ComfyUI takes GPU0, so this script does not start it: it belongs to the `image-studio` loadout (once Phase 06 is deployed; see below). While ComfyUI is running, the script also installs ComfyUI Manager inside it, so run it again after the first activation. InvokeAI is not started (it's behind the `studio` profile).

To activate `image-studio`, stop the active loadout first: the manager refuses (409) a loadout that is incompatible with the active one, such as `inference-4gpu`. In the UI, use Stop All and then Activate, or:

```bash
# (with LOADOUT_REQUIRE_AUTH on, add -H 'Authorization: Bearer <key>' to each curl; the key needs admin scope)
# 1. Stop the active loadout
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/stop"
# 2. Repeat until "switching": false, "active_profile": null and "last_error": null
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
# 3. Activate
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/image-studio"
# 4. Repeat until "switching": false, "active_profile": "image-studio" and "last_error": null
#    "active_profile" flips once the containers are created; vLLM needs minutes more before it serves.
#    If "switching" is false and "active_profile" has not changed, read "last_error".
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
```

#### Before activating: fill the Pair B slot

The loadout also starts `vllm-pair-b`, which serves `/data/models/vllm/current-b`. `deploy-phase03.sh` does not create that link. Without it the activation still reports success, then `vllm-pair-b` restart-loops (`docker logs vllm-pair-b`) and Open WebUI has no chat model, while ComfyUI still works.

The service expects the FP8 copy of the Huihui Coder390 model (served as `huihui-qwen3.8-27b-coder390-abliterated`). To make and assign it:

1. In the UI, open Resources, Models tab, and use "Download by repo id" to download `huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated` under the name `huihui-qwen3.8-27b-coder390-abliterated`.
2. Convert it on the workstation (CPU only; needs `qwen3.8-27b-fp8` from phase 03 as the reference): `bash scripts/convert-fp8-block.sh huihui-qwen3.8-27b-coder390-abliterated`. See [fp8-block-conversion.md](../../docs/runbooks/fp8-block-conversion.md).
3. In the same tab, under "Ready for vLLM", choose "Pair B" in "Load to Slot" for `huihui-qwen3.8-27b-coder390-abliterated-fp8` and press Load.

Another model needs `--served-model-name` changed in `docker/compose.inference.yml`.

#### Going back

Run the same steps with `inference-4gpu`. Rembg (`:8190`) also stays down after a stop, and `inference-4gpu` does not start it: `bash scripts/deploy-phase04.sh` on the workstation brings it back.

Monitor ComfyUI startup:

```bash
ssh kasemo@10.10.10.2 "docker logs -f comfyui"
```

---

## Step 3 — Download SDXL Checkpoint

Minimum required for image generation.

Do not `pip3 install` into the system Python (Ubuntu 26.04 refuses it). `scripts/lib/hf-hub.sh` provides `huggingface-cli`, from a venv at `~/.local/share/beta-forge/hf-venv` if the host has none:

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && source scripts/lib/hf-hub.sh && ensure_hf_hub && \
  huggingface-cli download stabilityai/stable-diffusion-xl-base-1.0 \
  --local-dir /data/models/comfyui/checkpoints/sdxl-base --include '*.safetensors'"
```

---

## Step 4 — Download Supporting Models

```bash
# SDXL VAE (fixes colour issues)
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && source scripts/lib/hf-hub.sh && ensure_hf_hub && \
  huggingface-cli download madebyollin/sdxl-vae-fp16-fix \
  --local-dir /data/models/comfyui/vae --include '*.safetensors'"

# Real-ESRGAN 4× upscale model
ssh kasemo@10.10.10.2 "wget -P /data/models/comfyui/upscale_models \
  https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth"
```

---

## Step 5 — Download FLUX.1-dev (Optional — Requires License)

FLUX.1-dev fills all 24GB of GPU0. Only use it when LLM inference on GPU0 is idle.

```bash
# Accept license at https://huggingface.co/black-forest-labs/FLUX.1-dev first
ssh kasemo@10.10.10.2 -t "cd ~/share/src/beta-workstation && source scripts/lib/hf-hub.sh && ensure_hf_hub && huggingface-cli login"

ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && source scripts/lib/hf-hub.sh && ensure_hf_hub && \
  huggingface-cli download black-forest-labs/FLUX.1-dev \
  --local-dir /data/models/comfyui/checkpoints/flux1-dev --include '*.safetensors'"
```

---

## Step 6 — Install Custom Nodes (in Browser)

Open `https://comfyui.ai.local` while the `image-studio` loadout is active (port 8188 is loopback only).

Navigate to **Manager → Install Missing Custom Nodes** and install:

| Node | Purpose |
|------|---------|
| ComfyUI Impact Pack | Segmentation, face detailers |
| ComfyUI Efficiency Nodes | Prompt scheduling, batching |
| ComfyUI ControlNet Aux | Preprocessors (canny, depth, pose) |
| WAS Node Suite | Utility nodes |

Restart after installing:

```bash
ssh kasemo@10.10.10.2 "docker restart comfyui"
```

---

## Step 7 — Validate

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/validate-phase04.sh"
```

Then confirm in the browser (`https://comfyui.ai.local`):
- Checkpoint visible in model list (refresh if needed)
- Queue a simple txt2img workflow, confirm output appears in `/data/outputs/comfyui/`
- `nvidia-smi` shows GPU0 VRAM at 8–12GB during generation

---

## Quick Reference

```bash
# Start/stop ComfyUI: switch loadouts as in Step 2

# Start InvokeAI (it uses GPU0: stop the active loadout first, as in Step 2)
ssh kasemo@10.10.10.2 "docker compose -f ~/share/src/beta-workstation/docker/compose.studio.yml --profile studio up -d invokeai"

# Check recent outputs
ssh kasemo@10.10.10.2 "ls -lt /data/outputs/comfyui/ | head -10"

# Monitor GPU during generation
ssh kasemo@10.10.10.2 "nvidia-smi dmon -s u -d 2"
```

---

## Troubleshooting

| Symptom | Check |
|---------|-------|
| Checkpoint not in model list | Confirm `.safetensors` exists in `/data/models/comfyui/checkpoints/`; restart container |
| ComfyUI Manager missing after update | Re-run `deploy-phase04.sh` — it re-installs if not found |
| FLUX.1 OOM | Confirm no other service holds GPU0 VRAM: `nvidia-smi` |
| Rembg not at `:8190` | `docker logs rembg` — CPU-only service, should start quickly |
