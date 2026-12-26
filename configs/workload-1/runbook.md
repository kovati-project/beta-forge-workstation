# Workload 1 — System Smoke Test

Checks chat, image generation and training on the GPUs, one after the other.

**This takes the models offline.** Each part needs its own loadout, and every switch stops
all GPU services: chat, embeddings and speech-to-text are away until step 5. A stop also
removes the containers, with everything they wrote outside mounted folders.
[Step 8 of the deploy runbook](../../docs/runbooks/adapress-next-deploy.md) lists what that
loses in ComfyUI and JupyterLab. Pick a quiet moment, and never start while a training job runs.

The commands run on the workstation, in the repo checkout, in one shell. The Python parts
need only the standard library. This guide was written from the compose files and the
loadouts; it has not been run from start to end on the workstation.

---

## Prerequisites

- Phases 02, 03, 04, 06, 07 and 10 are deployed, and `bash scripts/healthcheck.sh` shows no failure.
- Chat: `/data/models/vllm/qwen3.8-27b-fp8` (from phase 03) for the loadout `inference-4gpu`.
- Images: a checkpoint in `/data/models/comfyui/checkpoints`
  ([phase 04, step 3](../../plan/deployment/phase04-image-inference.md)), and a model in the
  Pair B slot, because `image-studio` starts `vllm-pair-b` too (same page, "Before activating").
- Training: `/data/models/vllm/qwen2.5-14b`, the `base_model` in `configs/axolotl/smoke_test.yml`
  ([phase 07, "Download the Base Model"](../../plan/deployment/phase07-training-pipeline.md)).

Paste this once. `loadout NAME` stops the active loadout, starts the named one, and waits.

```bash
AUTH=()     # with LOADOUT_REQUIRE_AUTH on: AUTH=(-H "Authorization: Bearer <admin key>")
manager() { curl -sS -m 30 --fail-with-body "${AUTH[@]}" "$@"; }
settled() { # settled <expected active_profile>: wait for the end of a switch
    local s
    while true; do
        s=$(manager http://localhost:8800/status) || return 1
        [ "$(jq -r .switching <<<"$s")" = true ] || break
        sleep 5
    done
    jq '{active_profile, last_error}' <<<"$s"
    [ "$(jq -r '[.active_profile, .last_error] | map(. // "none") | join(" ")' <<<"$s")" = "$1 none" ]
}
loadout() {
    if manager -X POST http://localhost:8800/stop && settled none \
        && manager -X POST "http://localhost:8800/activate/$1" && settled "$1"; then
        echo "OK: $1 is active"
    else
        echo "FAILED: $1 (see above)"
        return 1
    fi
}
BEFORE=$(manager http://localhost:8800/status | jq -r '.active_profile // "none"')
echo "To restore in step 5: $BEFORE"
```

A loadout is "active" once its containers exist. vLLM then needs minutes to load its model.

---

## Step 1 — Chat: 50 prompts to vLLM (all 4 GPUs)

Leave out the first line if `inference-4gpu` is already active. The second line waits for the
model; if that takes more than 15 minutes, press Ctrl-C and read `docker logs vllm-4gpu`.

```bash
loadout inference-4gpu
until curl -sf -m 5 http://localhost:8002/v1/models > /dev/null; do sleep 10; done
```

```bash
python3 - <<'EOF'
import json, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = "http://localhost:8002/v1"       # vllm-4gpu; other ports: docker/compose.inference.yml

def call(path, body=None):
    req = urllib.request.Request(BASE + path, json.dumps(body).encode() if body else None,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)

MODEL = call("/models")["data"][0]["id"]

def ask(i):
    answer = call("/chat/completions", {
        "model": MODEL, "max_tokens": 128,
        "messages": [{"role": "user", "content": f"Explain the number {i} in one sentence."}]})
    return answer["usage"]["completion_tokens"]

start = time.time()
with ThreadPoolExecutor(8) as pool:     # 8 at a time, vLLM batches them
    tokens = list(pool.map(ask, range(50)))
elapsed = time.time() - start
print(f"{MODEL}: {len(tokens)} answers, {sum(tokens)} tokens, "
      f"{sum(tokens) / elapsed:.0f} tok/s, {elapsed:.0f} s")
EOF
```

**Pass:** 50 answers and no traceback. Write down the tok/s and compare it with your next
run; the repo has no measured value for this test.

---

## Step 2 — Images: ComfyUI API (GPU 0)

The first start takes several minutes. If the second line doesn't end, press Ctrl-C and read
`docker logs comfyui`.

```bash
loadout image-studio
until curl -sf -m 5 http://localhost:8188/system_stats > /dev/null; do sleep 10; done
```

```bash
python3 - <<'EOF'
import json, sys, time, urllib.request

BASE = "http://localhost:8188"

def call(path, body=None):
    req = urllib.request.Request(BASE + path, json.dumps(body).encode() if body else None,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def text(t):
    return {"class_type": "CLIPTextEncode", "inputs": {"text": t, "clip": ["4", 1]}}

loader = call("/object_info/CheckpointLoaderSimple")["CheckpointLoaderSimple"]
names = loader["input"]["required"]["ckpt_name"][0]
if not names:
    sys.exit("No checkpoint in /data/models/comfyui/checkpoints (phase 04, step 3)")
checkpoint = next((n for n in names if "sd_xl_base" in n), names[0])
print("checkpoint:", checkpoint)

workflow = {
    "3": {"class_type": "KSampler", "inputs": {
        "seed": int(time.time()), "steps": 20, "cfg": 7.0, "sampler_name": "euler",
        "scheduler": "normal", "denoise": 1.0, "model": ["4", 0], "positive": ["6", 0],
        "negative": ["7", 0], "latent_image": ["5", 0]}},
    "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
    "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
    "6": text("a photo of an astronaut riding a horse on mars"),
    "7": text("ugly, blurry"),
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
    "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "smoke-test", "images": ["8", 0]}},
}
job = call("/prompt", {"prompt": workflow})["prompt_id"]
for _ in range(300):
    entry = call(f"/history/{job}").get(job)
    if entry:
        break
    time.sleep(2)
else:
    sys.exit("FAILED: no result after 10 minutes, see docker logs comfyui")
images = [i["filename"] for o in entry["outputs"].values() for i in o.get("images", [])]
if not images:
    sys.exit("FAILED: " + json.dumps(entry.get("status"))[:1500])
print("saved:", images)
EOF
```

**Pass:** it prints `saved:`, and the file is in `/data/outputs/comfyui/`.

---

## Step 3 — Training data (CPU)

`smoke_test.yml` reads `/data/datasets/text/formatted/train.jsonl`. The script writes made-up
examples there, and **stops with `FileExistsError` if the file is already there**: it could
be your real dataset. In that case skip this step and train on your file (only 20 steps), or
move the file away first.

```bash
python3 - <<'EOF'
import json, pathlib

topics = ["attention", "backpropagation", "tokenization", "FSDP", "LoRA", "quantization",
          "gradient checkpointing", "KV cache", "speculative decoding", "RLHF", "DPO", "RAG"]
out = pathlib.Path("/data/datasets/text/formatted/train.jsonl")
with out.open("x") as f:        # "x": never overwrite
    for i in range(10000):
        t = topics[i % len(topics)]
        f.write(json.dumps({
            "instruction": f"Example {i}: explain {t} briefly.", "input": "",
            "output": f"This is made-up answer number {i} about {t}. It only checks that training "
                      f"starts, takes a few steps and saves a result, so what it says about {t} "
                      "has no meaning and must not be used for a real model."}) + "\n")
print("wrote", out)
EOF
```

There are 10,000 short examples because training packs many of them into one sequence of
2,048 tokens and spreads the sequences over four GPUs. With a few hundred examples there is
hardly one sequence for each GPU.

---

## Step 4 — Training: Axolotl, 20 steps (all 4 GPUs)

Activating `training-lora-text` starts training at once, with the config that
`AXOLOTL_CONFIG` names. Set `AXOLOTL_CONFIG=smoke_test.yml` first, on the Settings page or in
`docker/.env`, and note the old value. **Without it, the full training run of
`qlora_4gpu.yml` starts.** The first line below checks the setting before it switches.

```bash
grep -qx 'AXOLOTL_CONFIG=smoke_test.yml' docker/.env && loadout training-lora-text
docker logs -f axolotl                  # ends when training ends
docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' axolotl
ls -l /data/checkpoints/axolotl/smoke-test-001/
```

Watch the GPUs in a second terminal with `nvidia-smi dmon -s u -d 2`.

**Pass:** `exited 0`, no out-of-memory or NCCL error in the log, adapter files in
`smoke-test-001/`, and all 4 GPUs were busy.

---

## Step 5 — Back to normal

1. Wait until step 4 shows `exited`: a stop kills a running job.
2. Set `AXOLOTL_CONFIG` back to its old value, or remove the line.
3. Restore the loadout that was active before. If this prints `none`, choose one yourself;
   `inference-4gpu` is the default.

   ```bash
   echo "$BEFORE"
   loadout "$BEFORE"
   ```

4. The stops also removed Label Studio, JupyterLab and Rembg. If you use them:
   `bash scripts/deploy-phase07.sh` (Label Studio, and JupyterLab when GPU 0 is free) and
   `bash scripts/deploy-phase04.sh` (Rembg).
5. If step 3 wrote the made-up data, delete `/data/datasets/text/formatted/train.jsonl`, so
   that nobody trains on it. `/data/checkpoints/axolotl/smoke-test-001/` can go too.

---

## Step 6 — Monitoring

- UI, Monitor page: all 4 GPUs show temperature, memory and utilization.
- Grafana at `https://ai.local/grafana/`: the dashboard "NVIDIA DCGM Exporter Dashboard"
  shows the load of steps 1, 2 and 4.
- Prometheus, on the workstation at `http://localhost:9091/targets`: everything is up, except
  the `vllm-*` targets of loadouts that are not active.

---

## Summary

| Step | Pass |
|---|---|
| 1 Chat | 50 answers, no error |
| 2 Images | image saved |
| 4 Training | `exited 0`, adapter saved, no OOM or NCCL error |
| 5 Back to normal | the earlier loadout is active, `AXOLOTL_CONFIG` is restored |
| 6 Monitoring | 4 GPUs shown, the load is visible in Grafana |
