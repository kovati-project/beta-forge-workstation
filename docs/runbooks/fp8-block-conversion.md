# Converting a BF16 model to FP8 that loads on the A5500s

Use this for any BF16 checkpoint with the same architecture as the default model
(`Qwen3_5ForConditionalGeneration`, e.g. the Huihui Qwen3.8-27B finetunes) that
you want to serve with vLLM on Adapress.

## Why `--quantization fp8` doesn't work here

The RTX A5500s (compute capability 8.6) have no native FP8. vLLM runs FP8 there
through the Marlin kernel, which needs every quantized layer's per-GPU slice to
be a multiple of 64 wide. Converting at load time (`--quantization fp8`)
quantizes every Linear layer, including `linear_attn.in_proj_a`/`in_proj_b`
(48 rows each, fused to a 96-wide `in_proj_ba`). Split across GPUs that's 48,
24 or 96 per GPU, none a multiple of 64, so the model fails to load at every
TP/PP layout.

The default model `qwen3.8-27b-fp8` loads because it was quantized ahead of time
with those layers (and norms, embeddings, `lm_head`, the vision tower) left in
BF16. This process makes the same kind of checkpoint from a BF16 one.

## What the converter does

[`scripts/convert-fp8-block.py`](../../scripts/convert-fp8-block.py), run by
[`scripts/convert-fp8-block.sh`](../../scripts/convert-fp8-block.sh):

- Uses `qwen3.8-27b-fp8` as the **reference**. It quantizes exactly the tensors
  the reference quantized (the ones with a `weight_scale_inv` there) and copies
  the reference's `quantization_config` verbatim, including the
  `modules_to_not_convert` list vLLM uses to skip layers.
- Format: FP8 e4m3 weights in 128×128 blocks, a BF16 `weight_scale_inv` per
  block (`W ≈ q × scale`, scale = block max / 448), dynamic activation scales.
  This is the same format as the reference, checked on its real weights.
- Refuses to run if the source's tensor names or shapes don't match the
  reference (different architecture), if the source is already quantized, or if
  any tensor's quantization error is above 5% (e4m3 gives about 2.6%).
- After writing, checks that every output tensor's name, dtype and shape matches
  the reference exactly.
- Needs no calibration data. It runs on the CPU in the vLLM image with no GPUs and
  no network, under `nice`, using half the cores. **The GPUs can keep serving
  while it runs.**
- Writes to `<dst>.partial` and renames to `<dst>` only on success. The BF16
  source is only read, never changed.
- Leaves `CONVERSION.json` in the output with the source, the reference, the date
  and the worst tensor error.

Output is about 29–31 GB per 27B model (the source is 52 GB).

## Steps

Run these on Adapress from the repo checkout (`cd ~/share/src/beta-workstation`).
Any account in the `docker` group works. `/data/models/vllm` is root-owned, and the
container does the writing.

### 1. Run the tests (8 s)

```bash
bash scripts/tests/test-fp8-convert.sh
```

### 2. Read-only check (about 15 s per model)

```bash
bash scripts/convert-fp8-block.sh huihui-qwen3.8-27b-abliterated --check
bash scripts/convert-fp8-block.sh huihui-qwen3.8-27b-coder390-abliterated --check
```

Expect `plan: 407 of 1199 tensors -> FP8 ...`, ten `rel err 0.026x` lines and
`check OK`. Anything else, stop.

### 3. Convert (CPU only, GPUs can stay in use; about 12 minutes per 27B model)

```bash
bash scripts/convert-fp8-block.sh huihui-qwen3.8-27b-abliterated
bash scripts/convert-fp8-block.sh huihui-qwen3.8-27b-coder390-abliterated
```

Each writes `/data/models/vllm/<name>-fp8`. Pass a second argument for another
output name, `--overwrite` to replace an existing output. Tuning:
`CONVERT_THREADS` / `CONVERT_CPUS` (default: half the cores),
`REFERENCE` (default `qwen3.8-27b-fp8`), `MODELS_DIR`, `VLLM_IMAGE`.

If it's interrupted, just run it again. The `.partial` directory is cleared on the
next run.

### 4. Inspect the output

```bash
cat /data/models/vllm/huihui-qwen3.8-27b-abliterated-fp8/CONVERSION.json
du -sh /data/models/vllm/*-fp8
```

`worst_relative_error.value` should be about 0.026–0.03.

### 5. Load test (needs all four GPUs)

The GPUs must be free first. Switch the loadout manager to **idle**. Then start
a one-off server with the same layout as `vllm-4gpu` (TP=2 × PP=2,
`CUDA_VISIBLE_DEVICES=0,3,1,2` so each TP pair is one NVLink bridge) on spare
port 8009. Like the compose services, publish it on `127.0.0.1` only: vLLM runs
without `--api-key`, so the LAN must not reach it (#213).

```bash
M=huihui-qwen3.8-27b-coder390-abliterated-fp8
source scripts/lib/vllm-image.sh   # vllm_image: the image the compose stack runs
docker run -d --name vllm-fp8-test --gpus all --ipc host -p 127.0.0.1:8009:8000 \
  -e CUDA_DEVICE_ORDER=PCI_BUS_ID -e CUDA_VISIBLE_DEVICES=0,3,1,2 \
  -e NCCL_P2P_LEVEL=NVL -e NCCL_SHM_DISABLE=0 \
  -v /data/models/vllm:/models:ro \
  -v "$PWD/configs/nccl/nccl.conf:/etc/nccl.conf:ro" \
  "$(vllm_image "$PWD")" \
  /models/$M --served-model-name $M \
  --tensor-parallel-size 2 --pipeline-parallel-size 2 \
  --max-num-batched-tokens 8192 --max-model-len 131072 \
  --gpu-memory-utilization 0.82 --max-num-seqs 16 --enable-prefix-caching \
  --language-model-only --enable-auto-tool-choice \
  --tool-call-parser qwen3_coder --reasoning-parser qwen3 \
  --host 0.0.0.0 --port 8000
docker logs -f vllm-fp8-test    # wait for "Application startup complete"
```

Do **not** pass `--quantization fp8`. vLLM reads the format from `config.json`.

Smoke test on the workstation (no API key: this is vLLM itself, and the served
name is the `$M` given above), then clean up:

```bash
curl -s localhost:8009/v1/chat/completions -H 'Content-Type: application/json' \
  -d "{\"model\":\"$M\",\"messages\":[{\"role\":\"user\",\"content\":\"Write a Python function that reverses a linked list.\"}],\"max_tokens\":400}" \
  | python3 -m json.tool | head -40
docker rm -f vllm-fp8-test
```

Then switch the loadout manager back to the profile you want.

### 6. Serve the FP8 copies: loadout `inference-huihui-fp8-dual`

The two Huihui FP8 copies have their own loadout, next to the BF16 ones:
`vllm-huihui-coder-fp8` on GPU0+3 (port 8005) and `vllm-huihui-fp8` on GPU1+2
(port 8004), plus `vllm-embed`. Activate it from the loadout manager.

**Clients.** Don't point clients at the vLLM ports: they are bound to
`127.0.0.1` on the workstation (#213). Use the
[stable LLM endpoint](stable-llm-endpoint.md), and pick the model with the
`model` field: `huihui-qwen3.8-27b-coder390-abliterated` or
`huihui-qwen3.8-27b-abliterated` (the served names have no `-fp8` suffix).
`kovati-chat` goes to the Coder390 copy in this loadout.

| Client | Base URL | API key |
| --- | --- | --- |
| Containers (n8n, Dify, OpenHands) | `http://loadout-manager:8801/v1` | none by default; `LLM_PROXY_API_KEY` when set |
| LAN (Continue, Copilot) | `https://ai.local/v1` | `LLM_PROXY_LAN_API_KEY`, as a Bearer token ([client setup](stable-llm-endpoint.md#lan-clients-continue-copilot-qwen-mcp-bridge-213)) |

**Ports.** The FP8 pair owns host ports 8004 and 8005, for checks on the
workstation itself (`curl localhost:8005/v1/models`). The BF16 services (`vllm-huihui`,
`vllm-huihui-coder`; loadouts `inference-huihui-4gpu` and
`inference-huihui-coder-4gpu`) are on 8014 and 8015. They use the same GPUs as
the FP8 pair, so they had been on 8004/8005 as well, which would collide if
both were started (#130, FR-16). Now they can't collide on a port, and the
loadout manager refuses to activate one while the other is active
(`incompatible_with`). Don't start both by hand with
`docker compose --profile huihui --profile huihui-fp8`: the ports no longer
clash, but the GPUs do, and the second container fails with out-of-memory.
The served model names are the same in both, so clients on the stable endpoint
need no change for the BF16 loadouts. Each BF16 loadout serves only its own
model, so the other name gets `404 model_not_found` there.

For another converted model, copy one of those services in
`docker/compose.inference.yml`: point it at the `-fp8` directory, and don't
pass `--quantization fp8` or `--dtype bfloat16`.

Or serve it from a pair slot: `vllm-pair-a` / `vllm-pair-b` run the same flags
as `vllm-huihui-coder-fp8` with no `--quantization` (#185), so pointing the slot
at the `-fp8` directory is enough (Models page, `POST /api/models/vllm/activate`
or `ln -sfn <name>-fp8 /data/models/vllm/current`). Their `--served-model-name`
assumes `current` holds the base copy and `current-b` the Coder390 copy; update
it if you point a slot at something else.

Measured 2026-11-28 (vLLM 0.23.0), both copies running at once:

| Pair | `--gpu-memory-utilization` | Weights / GPU | KV cache | Max context that fits |
| --- | --- | --- | --- | --- |
| GPU0+3 | 0.92 | 14.3 GiB | 184k tokens | 131,072 |
| GPU1+2 (vllm-embed also on GPU1) | 0.84 | 14.3 GiB | 124k tokens | **98,304** (131,072 needs 4.16 GiB, 3.98 available) |

Both decode at about 41 tok/s (BF16 in the 2×2 layout: about 24). That's why
the GPU1+2 service uses `--max-model-len 98304`. Raise it only if you move the
embedding model elsewhere and increase the utilization.

### 7. Publishing to Hugging Face (optional)

First check whether someone has already published the same model, revision
and format. The base Huihui model at `739e3c5` already has several (e.g.
`munekazu/Huihui-Qwen3.8-27B-abliterated-FP8`), so it isn't worth another
upload. Coder390-EfficientThink-abliterated had none on 2026-11-27.

1. Write the card in `configs/hf-model-cards/<RepoName>.md`, with real test
   results. `{{REPO_ID}}` is filled in automatically, and any other `{{...}}`
   placeholder blocks staging.
2. Stage the upload folder. The weights are hard-linked, so it uses no extra disk
   and the served copy is untouched:

   ```bash
   bash scripts/stage-hf-upload.sh huihui-qwen3.8-27b-coder390-abliterated-fp8 \
     <org>/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated-FP8 \
     configs/hf-model-cards/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated-FP8.md \
     huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated@14c13fcf593d692a5b96f29afecca6fe2fc030e6
   ```

   It replaces the upstream README with the card, adds `convert-fp8-block.py`
   and the Apache-2.0 `LICENSE`, and records the HF source id and revision in
   `CONVERSION.json`.
3. Upload as yourself, with a write token for the org (`hf auth login`):

   ```bash
   hf upload <org>/<RepoName> /data/models/hf-upload/<RepoName> . --repo-type model
   ```

4. Afterwards, remove the staging folder. This only drops the extra hard links:
   `docker run --rm -v /data/models:/m alpine rm -rf /m/hf-upload/<RepoName>`

### Rollback

The BF16 sources aren't changed. To undo, point the profile back and remove the
copy:

```bash
docker run --rm -v /data/models/vllm:/models alpine rm -rf /models/<name>-fp8
```

## Limits

- The source must have the reference's exact tensor layout. For a different
  architecture or size, you need a matching block-FP8 reference (e.g. the
  official `-FP8` release of the base model), passed with `REFERENCE=`.
- Weight-only rounding, no calibration. That matches how the reference was
  made, and FP8 at this block size is normally indistinguishable from BF16.
  It's still worth a short side-by-side with the BF16 model before retiring it.
