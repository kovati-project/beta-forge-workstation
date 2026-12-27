# TASK-090 — Validate Whisper STT API returns correct transcriptions

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original findings"
on is kept as history.

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| "Model mismatch": `/v1/models` lists `faster-whisper-small` | Fixed (was a misreading) | #106 (`c290abb3`) | `/v1/models` lists Hugging Face models, not the loaded one. `GET /api/voice/models` reads `/api/ps` (`loadout-manager/api/voice.py` 232-243) |
| Settings ignored: `WHISPER_MODEL`, `WHISPER_INFERENCE_DEVICE`, `WHISPER_COMPUTE_TYPE` and unsupported variables | Fixed | #106 (`c290abb3`) | `docker/compose.inference.yml` 527 (`WHISPER__MODEL` from `WHISPER_MODEL` in `docker/.env`), 545 (`WHISPER__COMPUTE_TYPE`, default `int8_float16`) |
| Healthcheck on `/v1/models` | Fixed | #106 (`c290abb3`) | `docker/compose.inference.yml` 556-561 probes `/health`; `test_whisper_health_probe.py`, `test_whisper_watch_403.py` |
| Model never downloaded: `pull-voice-models.sh` wrote outside the HF cache layout | Fixed in code; **needs a host check** | #106 (`c290abb3`) | `scripts/pull-voice-models.sh` 27-32 downloads `WHISPER_MODEL` into `/data/models/whisper/hub` |
| large-v3 does not fit on GPU 0 next to vLLM | Fixed in code; **needs a host check** | #261 (Refs #250) | Whisper is on GPU 2 (`docker/compose.inference.yml` 554) and a member only of the loadouts that leave room (`loadout-manager/profiles.yaml`, e.g. 59 and 63); the VRAM gate counts it (`test_vram_gate_vllm_and_whisper.py`, `test_whisper_loadout_membership.py`). #250 is still open |
| Transcription accuracy with large-v3 (the task's question) | **Needs a host check** | - | only `tiny.en` was tried (2026-11-14). #36 is open (`blocked:deploy`); waits for the next deploy |

---

## Original findings (history)

Written before the re-check above. Line numbers, ports, images and "defect" wording describe
the code and the host at that time.

**Issue:** #36
**Result: PARTIAL / model mismatch** — the service is up and serving, but **not the
model the spec calls for**.

### Verified

`GET http://localhost:9099/v1/models` returns HTTP 200:

```json
{"data":[{"id":"Systran/faster-whisper-small","created":1700733231,
          "object":"model","owned_by":"Systran","language":["en","zh","de","es","ru", ...]}]}
```

The container is up on host port 9099 and the OpenAI-compatible model endpoint
answers.

### The discrepancy

`docker/compose.voice.yml:6-29` specifies model **`large-v3`**. The running service
reports **`Systran/faster-whisper-small`**.

`small` is roughly 40x smaller than `large-v3` and materially less accurate,
particularly on accented speech, domain vocabulary and noisy input. Any transcription
accuracy assessment made against this deployment is measuring the wrong model, so the
task's core question — "are transcriptions correct?" — cannot be answered as specified
until the intended model is loaded.

### Not covered

Submitting a generated WAV to `/v1/audio/transcriptions` is a non-mutating inference
call and within remit, but was not reached before SSH access to the host became
intermittent. Deferred rather than assumed.

### Verdict

Service health passes; model provenance fails. Resolve the `large-v3` vs `small`
mismatch first, then re-run the transcription accuracy check.

### Resolution

Static analysis only; the live host was not reachable. Re-verify on the host (see
below).

**Two separate findings, one of which corrects this document.**

1. **The "model mismatch" was a misreading of `/v1/models`.** In the pinned image
   (`fedirz/faster-whisper-server:latest-cuda`, last built 2024-10-01 from upstream
   `caba05a`, i.e. v0.5.0) `GET /v1/models` is not "the loaded model". It queries the
   Hugging Face Hub for every CTranslate2 ASR model and sorts by download count. The
   first entry is `Systran/faster-whisper-small` (the most downloaded; `created`
   1700733231 matches that repo). The active model is `config.whisper.model`, which
   `whisper-1` requests and requests with no `model` field resolve to.
2. **`docker/compose.voice.yml` was nonetheless wrong.** The image reads nested
   settings with a double underscore (`WHISPER__MODEL`, pydantic
   `env_nested_delimiter="__"`). The file used `WHISPER_MODEL`,
   `WHISPER_INFERENCE_DEVICE` and `WHISPER_COMPUTE_TYPE`, all silently ignored, and
   `large-v3` is not the spelling the server expects (it takes the HF repo id).
   `WHISPER_BEAM_SIZE`, `WHISPER_LANGUAGE` and `WHISPER_VAD_FILTER` are not settings
   in this version at all. The deployment would only have ended up on large-v3
   because the image's `Dockerfile.cuda` itself sets
   `WHISPER__MODEL=Systran/faster-whisper-large-v3`.

Fixed in `docker/compose.voice.yml`: `WHISPER__MODEL=Systran/faster-whisper-large-v3`,
`WHISPER__INFERENCE_DEVICE=cuda`, `WHISPER__COMPUTE_TYPE=float16`,
`DEFAULT_LANGUAGE=en`; dropped the unsupported beam-size and VAD variables (VAD is a
per-request `vad_filter` form field). Healthcheck moved from `curl .../v1/models` to
`/health` via `python3.12` (curl is not guaranteed in the nvidia/cuda base).
`loadout-manager/api/voice.py` `/voice/status` likewise probes `/health`.

The model cache mount `/data/models/whisper:/root/.cache/huggingface` is correct
(HF cache is `$HF_HOME/hub`). Budget about 3 GB for large-v3. Models stay loaded for
300 s after the last request (`WHISPER__TTL`), then unload from the GPU.

#### To confirm on the host after redeploy

- `docker exec whisper env | grep -E 'WHISPER|DEFAULT_LANGUAGE'`
- `curl -s http://localhost:9099/api/ps` after one transcription request lists the
  loaded model (expect `Systran/faster-whisper-large-v3`).
- `nvidia-smi` shows about 3-6 GB held on GPU 0 while loaded.
- Then run the deferred `/v1/audio/transcriptions` accuracy check.

### Host re-check (2026-11-14, read-only)

- `docker exec whisper ... Config().whisper` on the running container:
  `model='Systran/faster-whisper-large-v3' ... compute_type=float16 ttl=300`. The
  env fix above is deployed; the server will load large-v3 for `whisper-1`.
- `curl localhost:9099/api/ps` returned `{"models":[]}` and `/data/models/whisper`
  was empty: large-v3 had never been downloaded or loaded. `pull-voice-models.sh`
  had used `--local-dir /data/models/whisper/Systran/...`, which is not the Hugging
  Face cache layout (`hub/models--Systran--faster-whisper-large-v3`) the server reads.
- `nvidia-smi`: GPU 0 had about 3.5 GB free (vllm-4gpu at
  `--gpu-memory-utilization 0.82`). float16 large-v3 (about 3.1 GB of weights plus
  working memory) does not fit there.
- API path: a 2.6 s Piper-generated WAV posted with
  `model=Systran/faster-whisper-tiny.en` returned
  `{"text":"The quick brown fox jumps over the lazy dog."}` in 4.6 s (tiny.en, about
  75 MB, was chosen to avoid loading large-v3 next to vLLM during the check).

Fix (branch `fix/voice-services`): `WHISPER_MODEL` in `docker/.env` is the one
setting (default `Systran/faster-whisper-large-v3`). `compose.voice.yml` passes it as
`WHISPER__MODEL`; Open WebUI and the Loadout Manager ask for `whisper-1`, which the
server resolves to it; `pull-voice-models.sh` downloads the same repo id into
`/data/models/whisper/hub`. Compute type defaults to `int8_float16` (about 1.6 GB).
`/api/voice/models` now reports `/api/ps` (loaded models), not `/v1/models`.
