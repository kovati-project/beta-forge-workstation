# Deployment Plans — AI Workstation

Deployment guides per phase. Checked against `scripts/deploy-phase*.sh` on 2026-12-25 (`main` at `df94175`). Guides marked **Historical** describe an earlier setup: do not run their commands. For an update of the running host, start at [`docs/runbooks/`](../../docs/runbooks/) and the root [README](../../README.md).

---

## System Reference

| Component | Value |
| --------- | ----- |
| Host | `adapress` — 10.10.10.2 |
| OS | Ubuntu 26.04 LTS |
| NVIDIA Driver | 595.71.05 |
| CUDA | 13.3 |
| Docker | Installed, default runtime = nvidia |
| GPUs | 4× RTX A5500 (24GB each = 96GB total) |
| NVLink Pair A | GPU0 ↔ GPU3 (14.062 GB/s) |
| NVLink Pair B | GPU1 ↔ GPU2 (14.062 GB/s) |
| SSH | `ssh kasemo@10.10.10.2` |

---

## Guides

| Phase | Guide | Guide state |
| ----- | ----- | ----------- |
| 02 — Host Baseline | [phase02-host-baseline.md](phase02-host-baseline.md) | Current |
| 03 — Text Inference | [phase03-text-inference.md](phase03-text-inference.md) | **Historical** |
| 04 — Image Inference | [phase04-image-inference.md](phase04-image-inference.md) | Current |
| 05 — Open WebUI | [phase05-open-webui.md](phase05-open-webui.md) | Current |
| 06 — Loadout Manager | [phase06-loadout-manager.md](phase06-loadout-manager.md) | **Historical** |
| 07 — Training Pipeline | [phase07-training-pipeline.md](phase07-training-pipeline.md) | Current |
| 08 — Agentic Workflows & MCP | [phase08-agentic-mcp.md](phase08-agentic-mcp.md) | Current |
| 09 — Storage, Vector DB & RAG | [phase09-storage-rag.md](phase09-storage-rag.md) | Current |
| 10 — Monitoring & Observability | [phase10-monitoring.md](phase10-monitoring.md) | Current |
| 11 — Code Generation | [phase11-code-generation.md](phase11-code-generation.md) | **Historical** |
| 12 — Voice I/O | [phase12-voice-io.md](phase12-voice-io.md) | **Historical** |
| 13 — Security Hardening | [phase13-security-hardening.md](phase13-security-hardening.md) | **Historical** |
| 14 — Operations Runbook | [phase14-operations-runbook.md](phase14-operations-runbook.md) | Current |
| 15 — Distro / Product Spec | *(no deployment — spec docs only in `distro/`)* | N/A |

---

## Workstation Checkout

The workstation runs from one git checkout, `~/share/src/beta-workstation` (also `/srv/src/src/beta-workstation`), updated with `git pull`; see the root [README](../../README.md#first-time-deploy). Nothing is copied over with `scp`. On a new host, after phase 02:

```bash
bash scripts/init-secrets.sh          # docker/.env
sudo bash scripts/setup-storage.sh    # /data
bash scripts/deploy-all.sh            # phases 03-14 (--dry-run lists them)
```

---

## Deployment Order

```text
Phase 03 — Text Inference          (vLLM + embeddings)
Phase 04 — Image Inference         (Rembg; ComfyUI via image-studio)
Phase 05 — Open WebUI              (UI + SearXNG)
Phase 06 — Loadout Manager         (GPU profile orchestrator)
Phase 07 — Training Pipeline       (Kohya + Axolotl + JupyterLab)
Phase 08 — Agentic Workflows & MCP (n8n + 4 MCP servers + Dify)
Phase 09 — Storage, Vector DB, RAG (MinIO + Qdrant + Postgres + Langfuse)
Phase 10 — Monitoring              (Prometheus + Grafana + DCGM)
Phase 11 — Code Generation         (OpenHands + Continue.dev)
Phase 12 — Voice I/O               (Piper TTS; Whisper comes with a loadout)
Phase 13 — Security Hardening      (Authentik + UFW + auditd)
Phase 14 — Operations Runbook      (systemd auto-start + backup + healthcheck)
```

**Ordering notes:**

- Commands run over `ssh` assume passwordless sudo on the workstation, as phase 02 requires.
- Phase 05 requires Phase 03 (`vllm-4gpu` and `vllm-embed` serving).
- Phases 07, 08 and 09 exit unless the Loadout Manager (Phase 06) is running.
- Phase 09 Postgres is separate from Phase 13 Authentik Postgres — both can run simultaneously.
- Phase 14 is last — it installs the units that start the stacks on boot.

---

## GPU Use per Loadout

Loadouts are defined in [`loadout-manager/profiles.yaml`](../../loadout-manager/profiles.yaml); switch them in the UI or through the API on `:8800` (with an API key when `LOADOUT_REQUIRE_AUTH` is on). The manager refuses (409) a loadout that is incompatible with the active one, so stop first: `POST /stop`, wait until `GET /status` shows `"switching": false`, `"active_profile": null` and `"last_error": null`, then `POST /activate/<name>`. Loadout Manager, when it starts, can adopt a vLLM server started by `deploy-phase03.sh` as the active loadout, so this applies to it too. A stop removes every container of the inference, training and studio compose files, including Label Studio, JupyterLab and Rembg. With `inference-4gpu` active again, `deploy-phase07.sh` restores Label Studio but not JupyterLab (GPU0 is held; see [phase 07](phase07-training-pipeline.md)), and `deploy-phase04.sh` restores Rembg.

| Loadout | GPUs | Services |
| ------- | ---- | -------- |
| `inference-4gpu` (default) | 0–3 | vllm-4gpu, vllm-embed, whisper |
| `inference-4gpu-large` | 0–3 | vllm-4gpu, whisper |
| `inference-huihui-4gpu` | 0–3 | vllm-huihui, vllm-embed, whisper |
| `inference-huihui-coder-4gpu` | 0–3 | vllm-huihui-coder, vllm-embed, whisper |
| `inference-huihui-fp8-dual` | 0–3 | vllm-huihui-coder-fp8, vllm-huihui-fp8, vllm-embed, whisper |
| `inference-pair-a` | 0, 3 | vllm-pair-a, vllm-embed (GPU 1) |
| `inference-pair-b` | 1, 2 | vllm-pair-b |
| `dual-stack` | 0–3 | vllm-pair-a, vllm-pair-b |
| `image-studio` | 0, 1, 2 | comfyui, rembg, vllm-pair-b |
| `training-lora-image` | 1, 2 | kohya, label-studio |
| `training-lora-text` | 0–3 | axolotl |
| `training-unsloth` | 0, 3 | unsloth |
| `idle` | none | none |

---

## Validate All Phases

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && for p in 03 04 05 06 07 08 09 10 11 12 13; do bash scripts/validate-phase\$p.sh; done"
```

Some checks assume a particular loadout (for example, ComfyUI needs `image-studio`).
