# Phase 07 — Training & Fine-Tuning Pipeline
[← Loadout Manager](06-loadout-manager.md) | [Next: Agentic Workflows →](08-agentic-mcp.md)

> Checked 2026-12-25 against `main` at `79c861c`. [`docker/compose.training.yml`](../../docker/compose.training.yml) is authoritative for images, ports, mounts and passwords; deploy with [`scripts/deploy-phase07.sh`](../../scripts/deploy-phase07.sh). See also [plan/deployment/phase07-training-pipeline.md](../deployment/phase07-training-pipeline.md).

---

## Objective
Deploy the full LoRA and fine-tuning stack: Kohya_ss for image LoRA training, Axolotl for text model fine-tuning, Unsloth for fast single/dual GPU LoRA, and Label Studio for training data tagging. Wire checkpoint and dataset storage to MinIO (Phase 09).

---

## GPU Assignment for Training

| Workload | GPUs | Strategy | Notes |
|----------|------|----------|-------|
| Image LoRA (Kohya) | [1, 2] | DDP | NVLink pair B, leaves GPU0 for ComfyUI test |
| Text LoRA (Unsloth) | [0, 3] | Single/dual | NVLink pair A |
| Full fine-tune (Axolotl) | [0,1,2,3] | FSDP | All GPUs, inference must be stopped |

---

## Step 1 — Docker Compose: Training Stack

The stack is [`docker/compose.training.yml`](../../docker/compose.training.yml). Every service is behind a compose profile except `label-studio`.

| Service | Host access | Host directory -> path in the container |
|---------|-------------|------------------------------------------|
| `kohya` (GPU 1, 2) | `https://kohya.ai.local`; `127.0.0.1:7860` | `/data/datasets/images` -> `/dataset`, `/data/models/comfyui/loras` -> `/output/loras`, `/data/checkpoints/kohya` -> `/output/checkpoints`, `/data/models/comfyui/checkpoints` -> `/models/checkpoints`, `configs/kohya` -> `/configs` (read-only) |
| `axolotl` (all 4) | none (batch job) | `/data/datasets/text` -> `/workspace/datasets`, `/data/checkpoints/axolotl` -> `/workspace/outputs`, `/data/models/vllm` -> `/workspace/models`, `configs/axolotl` -> `/workspace/configs` |
| `unsloth` (GPU 0, 3) | `https://unsloth.ai.local`; Studio `127.0.0.1:8501`, Jupyter `127.0.0.1:8889` | `/data/datasets/text` -> `/workspace/host/datasets`, `/data/checkpoints/unsloth` -> `/workspace/host/outputs`, `/data/models/vllm` -> `/workspace/host/models`; its own state: `/data/unsloth/workspace` -> `/workspace`, `/data/unsloth/studio` -> `/opt/unsloth-studio` |
| `label-studio` | `https://ai.local/label-studio/` | `/data/datasets` -> `/label-studio/files` |
| `jupyterlab` (GPU 0) | `https://ai.local/jupyter/`; `:8888/jupyter/` | `/data/datasets` -> `/home/jovyan/datasets`, `/data/notebooks` -> `/home/jovyan/work`, `/data/models` -> `/home/jovyan/models` |

In Unsloth, save LoRA output under `/workspace/host/outputs` (`/data/checkpoints/unsloth` on the host).

---

## Step 2 — Dataset Directory Structure

```bash
bash scripts/setup-storage-phase07.sh   # deploy-phase07.sh runs it too
```

It creates `/data/datasets/images/{raw,tagged,rejected}`, `/data/datasets/text/{raw,formatted,validation}`, `/data/datasets/audio/{raw,processed}`, `/data/checkpoints/{kohya,axolotl,unsloth}` and `/data/unsloth/{workspace,studio}`, and also the model, output and notebook directories the later phases use (the script's closing lines list them) and `/data/n8n` and `/data/n8n-files` for phase 08.

---

## Step 3 — Image LoRA Training Workflow

### Data Preparation
```bash
# Recommended: 15-30 images per concept for Dreambooth LoRA
# Crop to 1024×1024 for SDXL

# Put the originals in /data/datasets/images/raw/ (the Kohya container sees /dataset/raw)

# Tag images using WD14 tagger via Kohya UI:
# 1. Stop the active loadout, wait for the stop to finish, then activate:
#    curl -X POST http://localhost:8800/activate/training-lora-image
# 2. Open https://kohya.ai.local (or http://localhost:7860 on the workstation)
# 3. Tools → WD14 Captioning
# 4. Point at /dataset/raw
# 5. Run auto-tagging, then review and edit the captions

# Or use Label Studio for manual annotation:
# https://ai.local/label-studio/
# Create project → Image Captioning template
# Import images from /data/datasets/images/raw/

# Move images and their caption files into a <repeats>_<name> subfolder of tagged/:
mkdir -p /data/datasets/images/tagged/10_mystyle
mv /data/datasets/images/raw/* /data/datasets/images/tagged/10_mystyle/
```

Kohya's folder mode trains from `<repeats>_<name>` subfolders of the training directory (`10_mystyle` uses each image 10 times per epoch); point it at the parent, `/dataset/tagged`, not at the subfolder.

### Kohya Training Config (SDXL LoRA)
The settings are in [`configs/kohya/sdxl_lora.toml`](../../configs/kohya/sdxl_lora.toml) (sd-scripts option names): base model `/models/checkpoints/sdxl-base/sd_xl_base_1.0.safetensors`, `train_data_dir = "/dataset/tagged"`, `resolution = "1024,1024"`, `train_batch_size = 2`, output to `/output/loras` as `my_lora_v1`, `max_train_epochs = 20`, `learning_rate = 1e-4`, `optimizer_type = "AdamW8bit"`, `mixed_precision = "bf16"`, `network_dim = 32`, `network_alpha = 16`, TensorBoard logs in `/output/checkpoints/logs`.

The `kohya` container mounts `configs/kohya/` read-only as `/configs`. The file's first lines give the command that trains with it (on the workstation, with `training-lora-image` active):

```bash
docker exec -w /app/sd-scripts kohya accelerate launch --num_processes 1 \
  --mixed_precision bf16 sdxl_train_network.py --config_file /configs/sdxl_lora.toml
```

Nothing in the repository shows the Kohya UI loading this file; to train from the UI, enter its values there.

---

## Step 4 — Text LoRA Training (Axolotl)

### Config Template

The config is [`configs/axolotl/qlora_4gpu.yml`](../../configs/axolotl/qlora_4gpu.yml) (QLoRA, FSDP). It reads `/workspace/datasets/formatted/train.jsonl`, which is `/data/datasets/text/formatted/train.jsonl` on the host, and its `base_model` is `/workspace/models/qwen2.5-14b`.

### Run Training

Activating the loadout starts the `axolotl` service, and the service starts training at once (`torchrun ... /workspace/configs/${AXOLOTL_CONFIG:-qlora_4gpu.yml}`). Prepare the dataset and config first; set `AXOLOTL_CONFIG` in `docker/.env` to use another file from `configs/axolotl/`. No script downloads the base model (`qwen2.5-14b` under `/data/models/vllm`): get it first ([deployment guide](../deployment/phase07-training-pipeline.md#download-the-base-model)).

The manager refuses (409) a loadout that is incompatible with the active one, so stop that first and wait for the stop to finish ([deployment guide](../deployment/phase07-training-pipeline.md#activate-the-loadout-starts-training)).

```bash
curl -X POST http://localhost:8800/activate/training-lora-text

# Monitor
docker logs -f axolotl
nvidia-smi dmon -s u -d 2
```

---

## Step 5 — Label Studio for Dataset Management

```bash
docker compose -f docker/compose.training.yml up -d label-studio

# Access at https://ai.local/label-studio/ (links on the direct port :8081 point there)
# Login: admin@local.dev, password LABEL_STUDIO_PASSWORD in docker/.env
```

**Recommended Label Studio project templates:**

| Project Type | Template | Use Case |
|-------------|----------|----------|
| Image captioning | Image Captioning | SDXL/FLUX training captions |
| Preference data | Text Pairwise | RLHF / DPO datasets |
| NER/Classification | Named Entity Recognition | Domain-specific text extraction |
| Conversation | Conversational AI | Chat instruction fine-tuning |

**Export formats:**
- For Kohya: export as JSON, convert captions to `.txt` sidecar files
- For Axolotl: export as JSONL in Alpaca or ShareGPT format

---

## Step 6 — Dataset Format Conversion Scripts

This is the original sketch. The current script is
[`scripts/convert_labelstudio_to_alpaca.py`](../../scripts/convert_labelstudio_to_alpaca.py);
usage is in [the phase 07 deployment guide](../deployment/phase07-training-pipeline.md#dataset-format-converter).

```python
# ~/ai-workstation/scripts/convert_labelstudio_to_alpaca.py
"""Convert Label Studio conversational export to Alpaca JSONL for Axolotl."""
import json, sys
from pathlib import Path

def convert(input_path: str, output_path: str):
    with open(input_path) as f:
        tasks = json.load(f)
    
    records = []
    for task in tasks:
        ann = task.get("annotations", [{}])[0]
        result = ann.get("result", [])
        
        instruction = task["data"].get("instruction", "")
        input_text = task["data"].get("input", "")
        output_text = ""
        
        for r in result:
            if r.get("type") == "textarea":
                output_text = r["value"]["text"][0]
        
        if instruction and output_text:
            records.append({
                "instruction": instruction,
                "input": input_text,
                "output": output_text
            })
    
    with open(output_path, "w") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")
    
    print(f"Converted {len(records)} records → {output_path}")

if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
```

---

## Validation Checklist

- [ ] Kohya_ss web UI accessible at `https://kohya.ai.local`
- [ ] Label Studio accessible at `https://ai.local/label-studio/`, login works
- [ ] JupyterLab accessible at `:8888/jupyter/`
- [ ] Sample image LoRA training run completes (even 5 steps to verify setup)
- [ ] Output LoRA file appears in `/data/models/comfyui/loras/`
- [ ] LoRA loads in ComfyUI without errors
- [ ] Axolotl imports in the training image (this does not check the config; config errors show in `docker logs axolotl`): `docker compose -f docker/compose.training.yml --profile training run --rm axolotl python -c "import axolotl"`
- [ ] NCCL initializes across all 4 GPUs in training container

---

## Notes
- Never run training and inference on the same GPUs — the loadout manager enforces this but double-check before long training runs
- Save Kohya configs as `.toml` files in version control — they are the reproducibility artifact for each LoRA
- Axolotl FSDP requires all GPUs to have identical VRAM — confirmed on your 4x A5500
- Checkpoint every epoch minimum — training on 4 GPUs at this scale is expensive to restart from scratch
- Label Studio data lives in a Docker volume — include it in backup strategy (Phase 14)
