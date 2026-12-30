# Phase 07 — Training Pipeline

**Services:** Label Studio (`:8081`), JupyterLab (`:8888`), Kohya (`:7860`), Axolotl, Unsloth  
**Compose file:** `docker/compose.training.yml`  
**Scripts:** `setup-storage-phase07.sh`, `deploy-phase07.sh`, `validate-phase07.sh`

---

## Prerequisites

- [ ] Phase 02 complete (driver, CUDA, Docker)
- [ ] Phase 06 deployed — Loadout Manager running at `:8800` (the deploy script exits without it)
- [ ] Phase 04 deployed — SDXL checkpoint downloaded (required for image LoRA)
- [ ] For text fine-tuning: a base model under `/data/models/vllm` (phase 03 downloads only Qwen3.8-27B-FP8; see "Download the Base Model" below)
- [ ] The workstation checkout `~/share/src/beta-workstation` is up to date (`git pull --ff-only`)
- [ ] Disk space: ≥100GB free for datasets + checkpoints

Kohya, Axolotl and Unsloth are started by their loadouts (`training-lora-image`, `training-lora-text`, `training-unsloth`).

**Browser steps that use `https://*.ai.local` need phase 13 first.** Only `deploy-phase13.sh` deploys Caddy, which serves those names. Do those steps after phase 13, once the client resolves the names and trusts Caddy's root CA and the Authentik forward-auth provider is in domain-level mode (no script sets that): [caddy-subpaths.md, "One-time host steps"](../../docs/runbooks/caddy-subpaths.md#one-time-host-steps) and [authentik-https.md](../../docs/runbooks/authentik-https.md).

---

## Step 1 — Create Storage Layout

```bash
ssh kasemo@10.10.10.2 "bash ~/share/src/beta-workstation/scripts/setup-storage-phase07.sh"
```

Creates (`deploy-phase07.sh` runs it too; on a re-run the owners stay, see [Owners under `/data`](../../scripts/README.md#owners-under-data)):
- `/data/datasets/{images,text,audio}`
- `/data/datasets/images/{raw,tagged,rejected}`
- `/data/datasets/text/{raw,formatted,validation}`
- `/data/datasets/audio/{raw,processed}`
- `/data/checkpoints/{kohya,axolotl,unsloth}`
- `/data/unsloth/{workspace,studio}` (Unsloth's own state)
- `/data/models/comfyui/{loras,checkpoints,vae,controlnet,embeddings,upscale_models}` and `/data/models/{vllm,hf-cache,whisper,piper,invokeai}`
- `/data/outputs/{comfyui,invokeai,upscaled,rembg}`, `/data/audio`, `/data/notebooks`
- `/data/n8n` and `/data/n8n-files` (owned by uid 1000, for phase 08)

---

## Step 2 — Start Label Studio and JupyterLab

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/deploy-phase07.sh"
```

JupyterLab reserves GPU0, so it is started only when the active loadout leaves GPU0 free (for example `training-lora-image`); `PHASE07_FORCE_JUPYTERLAB=1` overrides that. It also needs a `JUPYTER_TOKEN` in `docker/.env` that is not `changeme`. A service listed in `DISABLED_SERVICES` is skipped.

URLs:
```
Label Studio  → https://ai.local/label-studio/  (admin@local.dev, LABEL_STUDIO_PASSWORD in docker/.env)
JupyterLab    → https://ai.local/jupyter/ (JUPYTER_TOKEN in docker/.env)
```

---

## Step 3 — Validate

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/validate-phase07.sh"
```

Expected: no failed checks; manual checks are listed.

---

## Step 4 — Credentials

There are no placeholder credentials to replace: `LABEL_STUDIO_PASSWORD` and `JUPYTER_TOKEN` come from `docker/.env`, and both services refuse to start when theirs is empty.

---

## Image LoRA Training (Kohya)

### Prepare Dataset

```bash
# Copy 15–30 images (1024×1024) to the raw directory
scp my_images/*.jpg kasemo@10.10.10.2:/data/datasets/images/raw/
```

Tag images using Kohya's WD14 auto-tagger:
1. Open `https://kohya.ai.local` (after starting Kohya, see below; port 7860 is loopback only)
2. Tools → WD14 Captioning → point at `/dataset/raw` (the container mounts `/data/datasets/images` as `/dataset`)
3. Review and correct tags
4. Move the images and their caption files into a `<repeats>_<name>` subfolder of `tagged`, for example `/data/datasets/images/tagged/10_mystyle/`. Kohya's folder mode trains only from such subfolders: images placed directly in `tagged/` are not used. The number sets the repeats (here each image is used 10 times per epoch).

```bash
ssh kasemo@10.10.10.2 "mkdir -p /data/datasets/images/tagged/10_mystyle && mv /data/datasets/images/raw/* /data/datasets/images/tagged/10_mystyle/"
```

Or annotate manually in Label Studio (`https://ai.local/label-studio/`; port 8081 alone does not serve a working UI).

### Activate the Loadout (Starts Kohya)

Stop first: the manager refuses (409) a loadout that is incompatible with the active one, and `training-lora-image` is incompatible with `inference-4gpu`. The loadout uses GPU1 and GPU2 and starts `kohya` and `label-studio`.

```bash
# (with LOADOUT_REQUIRE_AUTH on, add -H 'Authorization: Bearer <key>' to each curl; the key needs admin scope)
# 1. Stop the active loadout
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/stop"
# 2. Repeat until "switching": false, "active_profile": null and "last_error": null
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
# 3. Activate
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/training-lora-image"
# 4. Repeat until "switching": false, "active_profile": "training-lora-image" and "last_error": null
#    "active_profile" flips once the containers are created; vLLM needs minutes more before it serves.
#    If "switching" is false and "active_profile" has not changed, read "last_error".
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
```

### Configure and Train

The `kohya` container mounts the repository's `configs/kohya/` read-only as `/configs` (`docker/compose.training.yml`), so the template is `/configs/sdxl_lora.toml` inside it. Its first lines give the command that trains with it from the command line, with sd-scripts, on the workstation while `training-lora-image` is active:

```bash
docker exec -w /app/sd-scripts kohya accelerate launch --num_processes 1 \
  --mixed_precision bf16 sdxl_train_network.py --config_file /configs/sdxl_lora.toml
```

The mount is read-only, so change values in the checkout. Copy the template rather than edit it (a changed tracked file can stop a later `git pull --ff-only`), for example `cp configs/kohya/sdxl_lora.toml configs/kohya/<name>.toml`, and pass `--config_file /configs/<name>.toml`. Nothing in the repo shows the GUI loading this file; to train from the GUI at `https://kohya.ai.local` instead, enter its values there, with the paths the container sees:

| Setting | Value in the container | On the host |
|---------|------------------------|-------------|
| Base model | `/models/checkpoints/sdxl-base/sd_xl_base_1.0.safetensors` | `/data/models/comfyui/checkpoints/...` |
| Training images (the parent folder, not `10_mystyle`) | `/dataset/tagged` | `/data/datasets/images/tagged` |
| LoRA output | `/output/loras` | `/data/models/comfyui/loras` |
| Logs | `/output/checkpoints/logs` | `/data/checkpoints/kohya/logs` |

The template has `train_data_dir = "/dataset/tagged"`, `output_name = "my_lora_v1"`, `max_train_epochs = 20` (adjust for dataset size) and `learning_rate = 1e-4`.

The LoRA in `/data/models/comfyui/loras/` is immediately usable in ComfyUI.

### Return to Inference

**Wait until training has finished**: a stop kills a running job. Kohya's container keeps running after a job ends, so check the GUI or `ssh kasemo@10.10.10.2 "docker logs --tail 20 kohya"` for a run started there. A run started with `docker exec` shows in neither: it has finished when that `docker exec` command returns.

```bash
# (with LOADOUT_REQUIRE_AUTH on, add -H 'Authorization: Bearer <key>' to each curl; the key needs admin scope)
# 1. Stop the active loadout
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/stop"
# 2. Repeat until "switching": false, "active_profile": null and "last_error": null
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
# 3. Activate
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/inference-4gpu"
# 4. Repeat until "switching": false, "active_profile": "inference-4gpu" and "last_error": null
#    "active_profile" flips once the containers are created; vLLM needs minutes more before it serves.
#    If "switching" is false and "active_profile" has not changed, read "last_error".
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
```

A stop also removes Label Studio and JupyterLab (`compose.training.yml`). Running `deploy-phase07.sh` again with `inference-4gpu` active brings back Label Studio only: JupyterLab stays down while a loadout holds GPU0 (the script prints `jupyterlab: not started: loadout 'inference-4gpu' holds GPU0` and exits 0). `PHASE07_FORCE_JUPYTERLAB=1 bash scripts/deploy-phase07.sh` starts it anyway, sharing GPU0 with vLLM, so a notebook that uses the GPU can run vLLM out of memory.

Rembg (`:8190`) also stays down after a stop, and `inference-4gpu` does not start it: `bash scripts/deploy-phase04.sh` on the workstation brings it back.

---

## Text Fine-Tuning (Axolotl)

### Prepare Dataset

```bash
# Option A: write Alpaca JSONL directly
cat > /tmp/train.jsonl << 'EOF'
{"instruction": "Summarise this document.", "input": "...", "output": "..."}
EOF
scp /tmp/train.jsonl kasemo@10.10.10.2:/data/datasets/text/formatted/train.jsonl

# Option B: export from Label Studio and convert (on the workstation, in ~/share/src/beta-workstation)
python3 scripts/convert_labelstudio_to_alpaca.py export.json \
  /data/datasets/text/formatted/train.jsonl
```

### Download the Base Model

The default `configs/axolotl/qlora_4gpu.yml` has `base_model: /workspace/models/qwen2.5-14b`, which is `/data/models/vllm/qwen2.5-14b` on the host. No script downloads it, and the config does not name a Hugging Face repository. `Qwen/Qwen2.5-14B-Instruct` below is our suggestion (a Qwen2 model, which the config expects), not something the config names:

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && source scripts/lib/hf-hub.sh && ensure_hf_hub && \
  huggingface-cli download Qwen/Qwen2.5-14B-Instruct \
  --local-dir /data/models/vllm/qwen2.5-14b"
```

For 32B, download `Qwen/Qwen2.5-32B-Instruct` to another directory there and change `base_model`.

### Edit Config

```bash
ssh kasemo@10.10.10.2 "cp ~/share/src/beta-workstation/configs/axolotl/qlora_4gpu.yml \
  ~/share/src/beta-workstation/configs/axolotl/my_run.yml"
ssh kasemo@10.10.10.2 "nano ~/share/src/beta-workstation/configs/axolotl/my_run.yml"
```

Update:
- `output_dir: /workspace/outputs/my-run-001`
- `num_epochs: 3`
- `base_model`, only if you use a model other than `qwen2.5-14b`
- `path` under `datasets`, only if your file is not `train.jsonl`. It names the file itself, as the container sees it: `/data/datasets/text/` is `/workspace/datasets/`. Do not put a bare file name under `data_files`; axolotl looks for it in its own working directory. If the log says `data_files must be either a string or list of strings`, there is no file at `path`.

### Activate the Loadout (Starts Training)

Activating `training-lora-text` starts the `axolotl` container, which trains at once with the file in `configs/axolotl/` named by `AXOLOTL_CONFIG` (default `qlora_4gpu.yml`). Set `AXOLOTL_CONFIG=my_run.yml` in `docker/.env` (or in the UI settings) first.

Every start reads the dataset files and prepares them anew, so a replaced `train.jsonl` is used; a `dataset_prepared_path` in a config is ignored. A resumed run reads the files as they are then.

Stop first, then activate:

```bash
# (with LOADOUT_REQUIRE_AUTH on, add -H 'Authorization: Bearer <key>' to each curl; the key needs admin scope)
# 1. Stop the active loadout
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/stop"
# 2. Repeat until "switching": false, "active_profile": null and "last_error": null
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
# 3. Activate
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/training-lora-text"
# 4. Repeat until "switching": false, "active_profile": "training-lora-text" and "last_error": null
#    "active_profile" flips once the containers are created; vLLM needs minutes more before it serves.
#    If "switching" is false and "active_profile" has not changed, read "last_error".
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
```

Then monitor:

```bash
ssh kasemo@10.10.10.2 "docker logs -f axolotl"
ssh kasemo@10.10.10.2 "nvidia-smi dmon -s u -d 2"
```

Checkpoints saved to `/data/checkpoints/axolotl/my-run-001/`.

### Return to Inference

**Wait until training has finished**: a stop kills a running job. The `axolotl` container exits when training ends; this shows `exited 0` after a successful run:

```bash
ssh kasemo@10.10.10.2 "docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' axolotl"
```

```bash
# (with LOADOUT_REQUIRE_AUTH on, add -H 'Authorization: Bearer <key>' to each curl; the key needs admin scope)
# 1. Stop the active loadout
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/stop"
# 2. Repeat until "switching": false, "active_profile": null and "last_error": null
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
# 3. Activate
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/inference-4gpu"
# 4. Repeat until "switching": false, "active_profile": "inference-4gpu" and "last_error": null
#    "active_profile" flips once the containers are created; vLLM needs minutes more before it serves.
#    If "switching" is false and "active_profile" has not changed, read "last_error".
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | jq '{switching, phase, active_profile, last_error}'"
```

Label Studio, JupyterLab and Rembg are down after the stop; [Return to Inference](#return-to-inference) under Image LoRA says how to bring each back.

---

## Dataset Format Converter

```bash
# Convert Label Studio JSON export to Alpaca JSONL
python3 scripts/convert_labelstudio_to_alpaca.py \
  /path/to/labelstudio-export.json \
  /data/datasets/text/formatted/train.jsonl
```

Input: Label Studio export in the JSON format (not JSON-MIN or CSV) with `instruction` / `input` fields and `textarea` annotation results.  
Output: One `{"instruction": ..., "input": ..., "output": ...}` JSON object per line.

Unannotated and cancelled (skipped in the UI) tasks, and tasks without textarea
text or an instruction, are left out and counted in the summary. If no record is
left, the script exits 1 and does not write the output file.

A task with several annotations gives one record, from the first annotation in
export order that is not cancelled and has textarea text.

The Image Captioning template has no `instruction` field, so give one for all tasks
that lack it (tasks with their own keep it):

```bash
python3 scripts/convert_labelstudio_to_alpaca.py \
  /path/to/captioning-export.json \
  /data/datasets/text/formatted/train.jsonl \
  --default-instruction "Describe this image."
```

The records hold the captions only, not the image paths.

---

## Quick Reference

```bash
# Check always-on services
ssh kasemo@10.10.10.2 "docker ps --filter name=label-studio --filter name=jupyterlab"

# JupyterLab token: stored as JUPYTER_TOKEN in ~/share/src/beta-workstation/docker/.env
# (open the file on the workstation; do not print it into logs or shared terminals)

# Monitor GPU during training
ssh kasemo@10.10.10.2 "nvidia-smi dmon -s u -d 2"

# Check training output directory
ssh kasemo@10.10.10.2 "ls -lt /data/checkpoints/axolotl/"

# Check LoRA output directory (use in ComfyUI)
ssh kasemo@10.10.10.2 "ls -lt /data/models/comfyui/loras/"

# Stop the active loadout
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/stop"
```

---

## Troubleshooting

| Symptom | Check |
|---------|-------|
| CUDA OOM during Axolotl | Reduce `micro_batch_size` or `sequence_len` in the YAML config |
| NCCL timeout during training | Verify NVLink: `nvidia-smi topo -m`; confirm `ipc: host` is set in `compose.training.yml` |
| Kohya shows wrong GPU | `docker inspect kohya \| grep NVIDIA_VISIBLE_DEVICES` — should show `1,2` |
| Label Studio login fails | Check `LABEL_STUDIO_PASSWORD` in `docker/.env` and `docker logs label-studio` |
| JupyterLab no GPU | Check `docker logs jupyterlab` for CUDA errors; verify GPU0 is free (`nvidia-smi`) |
| Permission denied on `/data/datasets` | `ssh kasemo@10.10.10.2 "sudo chown -R kasemo:kasemo /data/datasets"` |
| Axolotl exits immediately | Check `docker logs axolotl` for a config YAML error |
