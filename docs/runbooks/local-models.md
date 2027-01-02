# Local models on a client with its own GPU

A fallback for when the workstation is away: Huihui Qwen3.8-27B abliterated, 4-bit, served on
the client itself by [`configs/local-4090/compose.yml`](../../configs/local-4090/compose.yml).
Written for an RTX 4090 (24 GB), optionally with an RTX 5070 Ti (16 GB).

| Service | GPUs | Context |
|---|---|---|
| `vllm-huihui-4090` | 4090 | 57,344 tokens |
| `vllm-huihui-split` | 4090 + 5070 Ti | 98,304 tokens |

Both serve `huihui-qwen3.8-27b-abliterated-awq` on `http://127.0.0.1:8010/v1`, reachable from
that machine only. Run one of them at a time. The model is uncensored (abliterated).

## Set up

Needs Docker with the NVIDIA container toolkit. Download the weights (the pinned revision is
in the compose file's header):

```bash
hf download shawnw3i/Huihui-Qwen3.8-27B-abliterated-AWQ-MTP \
  --revision 2ed4fd44ddc181a74659737e6189cc95bd7945c9 \
  --local-dir ~/models/vllm/huihui-qwen3.8-27b-abliterated-awq
```

The GPUs default to index 0 (4090) and 1 (5070 Ti). If yours differ (`nvidia-smi -L`), put
`LOCAL_4090_GPU` and `LOCAL_5070TI_GPU` in a `.env` file next to the compose file (git ignores
it). To keep
models elsewhere, set `LOCAL_MODELS_DIR` there.

The split service also needs the 4090 to come before the 5070 Ti in PCI order
(`nvidia-smi -L`). vLLM numbers the cards that way, so the two settings do not change which
card is stage 1.

## Start and stop

```bash
docker compose -f configs/local-4090/compose.yml up -d vllm-huihui-4090     # or vllm-huihui-split
docker compose -f configs/local-4090/compose.yml logs -f
curl -s http://127.0.0.1:8010/v1/models
docker compose -f configs/local-4090/compose.yml stop
```

The workstation's `start-all.sh`, `update.sh` and reset scripts do not touch this file.

## Clients

The [Continue templates](../../configs/continue/config.yaml) have entries for port 8010, which
declare the split service's 98,304 tokens: with `vllm-huihui-4090`, set their
`contextLength` to 57344. They also have entries for a llama.cpp server on port 8080 (container `llama-huihui-4090`), which
this repository does not provide; delete those if you do not run one. It cannot share the 4090
with the vLLM services.

## Blocking Copilot (optional)

To keep a client away from GitHub Copilot's services,
[`scripts/block-copilot-hosts.sh`](../../scripts/block-copilot-hosts.sh) blocks its host names
in `/etc/hosts`. This is not complete: the token request to `api.github.com` still goes out,
and a new host name gets past. With no option it only prints what it would write; read its header first.

```bash
sudo bash scripts/block-copilot-hosts.sh --apply    # --check, --remove
```
