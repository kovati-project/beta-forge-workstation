# Phase 07 — Training Pipeline

**Services:** Label Studio (`:8081`), JupyterLab (`:8888`), Kohya (`:7860`), Axolotl, Unsloth  
**Compose file:** `docker/compose.training.yml`  
**Scripts:** `setup-storage-phase07.sh`, `deploy-phase07.sh`, `validate-phase07.sh`

---

## Prerequisites

- [ ] Phase 02 complete (driver, CUDA, Docker)
- [ ] Phase 06 deployed — Loadout Manager running at `:8800` (the deploy script exits without it)
- [ ] Phase 04 deployed — SDXL checkpoint downloaded (required for image LoRA)
- [ ] Phase 03 deployed — Qwen2.5-32B downloaded (required for text fine-tuning)
- [ ] The workstation checkout `~/share/src/beta-workstation` is up to date (`git pull --ff-only`)
- [ ] Disk space: ≥100GB free for datasets + checkpoints

Kohya, Axolotl and Unsloth are started by their loadouts (`training-lora-image`, `training-lora-text`, `training-unsloth`).

---

## Step 1 — Create Storage Layout

```bash
ssh kasemo@10.10.10.2 "bash ~/share/src/beta-workstation/scripts/setup-storage-phase07.sh"
```

Creates:
- `/data/datasets/{images,text,audio}`
- `/data/datasets/images/{raw,tagged,rejected}`
- `/data/datasets/text/{raw,formatted,validation}`
- `/data/checkpoints/{kohya,axolotl,unsloth}`
- `/data/configs/kohya`

---

## Step 2 — Start Label Studio and JupyterLab

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/deploy-phase07.sh"
```

JupyterLab reserves GPU0, so it is started only when the active loadout leaves GPU0 free (for example `training-lora-image`); `PHASE07_FORCE_JUPYTERLAB=1` overrides that. It also needs a `JUPYTER_TOKEN` in `docker/.env` that is not `changeme`. A service listed in `DISABLED_SERVICES` is skipped.

URLs:
```
Label Studio  → http://10.10.10.2:8081          (admin@local.dev, LABEL_STUDIO_PASSWORD in docker/.env)
JupyterLab    → http://10.10.10.2:8888/jupyter/ (JUPYTER_TOKEN in docker/.env)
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
2. Tools → WD14 Captioning → point at `/dataset/images/raw`
3. Review and correct tags
4. Move tagged images to `/data/datasets/images/tagged/`

Or annotate manually in Label Studio (`http://10.10.10.2:8081`).

### Activate the Loadout (Starts Kohya)

```bash
# GPU1+2 for Kohya; the loadout starts kohya and label-studio
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/training-lora-image"

# Wait for switching to complete
ssh kasemo@10.10.10.2 "curl -s http://localhost:8800/status | python3 -m json.tool"
```

### Configure and Train

Edit the config template on the workstation:

```bash
ssh kasemo@10.10.10.2 "cp ~/share/src/beta-workstation/configs/kohya/sdxl_lora.toml \
  /data/configs/kohya/my_concept_v1.toml"
ssh kasemo@10.10.10.2 "nano /data/configs/kohya/my_concept_v1.toml"
```

Key values to update:
- `output_name = "my_concept_v1"`
- `max_train_epochs = 20` (adjust for dataset size)
- `learning_rate = 1e-4`

Open `https://kohya.ai.local`, load the TOML config, and start training.

Output LoRA saved to `/data/models/comfyui/loras/` — immediately usable in ComfyUI.

### Return to Inference

```bash
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/inference-4gpu"
```

---

## Text Fine-Tuning (Axolotl)

### Prepare Dataset

```bash
# Option A: write Alpaca JSONL directly
cat > /tmp/train.jsonl << 'EOF'
{"instruction": "Summarise this document.", "input": "...", "output": "..."}
EOF
scp /tmp/train.jsonl kasemo@10.10.10.2:/data/datasets/text/formatted/train.jsonl

# Option B: export from Label Studio and convert
python3 scripts/convert_labelstudio_to_alpaca.py export.json \
  /data/datasets/text/formatted/train.jsonl
```

### Edit Config

```bash
ssh kasemo@10.10.10.2 "cp ~/share/src/beta-workstation/configs/axolotl/qlora_4gpu.yml \
  ~/share/src/beta-workstation/configs/axolotl/my_run.yml"
ssh kasemo@10.10.10.2 "nano ~/share/src/beta-workstation/configs/axolotl/my_run.yml"
```

Update:
- `output_dir: /workspace/outputs/my-run-001`
- `num_epochs: 3`
- `base_model: /workspace/models/qwen2.5-32b` (or another model path)

### Activate the Loadout (Starts Training)

Activating `training-lora-text` starts the `axolotl` container, which trains at once with the file in `configs/axolotl/` named by `AXOLOTL_CONFIG` (default `qlora_4gpu.yml`). Set `AXOLOTL_CONFIG=my_run.yml` in `docker/.env` (or in the UI settings) first.

```bash
# All 4 GPUs for Axolotl
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/training-lora-text"

# Monitor
ssh kasemo@10.10.10.2 "docker logs -f axolotl"
ssh kasemo@10.10.10.2 "nvidia-smi dmon -s u -d 2"
```

Checkpoints saved to `/data/checkpoints/axolotl/my-run-001/`.

### Return to Inference

```bash
ssh kasemo@10.10.10.2 "curl -sX POST http://localhost:8800/activate/inference-4gpu"
```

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

# JupyterLab token
ssh kasemo@10.10.10.2 "grep '^JUPYTER_TOKEN=' ~/share/src/beta-workstation/docker/.env"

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
