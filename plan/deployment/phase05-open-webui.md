# Phase 05 — Open WebUI

**Services:** Open WebUI (`:3000`), SearXNG (`:8080`, loopback only)  
**Compose file:** `docker/compose.webui.yml`  
**Scripts:** `deploy-phase05.sh`, `validate-phase05.sh`

---

## Prerequisites

- [ ] Phase 03 deployed: `vllm-4gpu` serves `qwen3.8-27b` on `:8002` and `vllm-embed` serves `nomic-embed-text` on `:8003` (the deploy script exits otherwise)
- [ ] `docker/.env` exists (`bash scripts/init-secrets.sh`)
- [ ] The workstation checkout `~/share/src/beta-workstation` is up to date (`git pull --ff-only`)

---

## Step 1 — Secrets

Nothing to edit by hand. `WEBUI_SECRET_KEY` comes from `docker/.env` (`scripts/init-secrets.sh`), and the deploy script renders `configs/searxng/settings.yml` from its template and adds `MCP_AUTH_TOKEN` and `WEBUI_ADMIN_PASSWORD` when missing.

---

## Step 2 — Deploy

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/deploy-phase05.sh"
```

The script:
1. Confirms `vllm-4gpu` and `vllm-embed` are serving
2. Renders the SearXNG config
3. Ensures the MCP token and the Open WebUI admin password in `docker/.env`
4. Starts Open WebUI and SearXNG
5. Waits for Open WebUI on `:3000`

---

## Step 3 — Sign In as Admin

Open `http://10.10.10.2:3000` in a browser.

Sign in as `WEBUI_ADMIN_EMAIL` (default `admin@kovati.local`) with the initial `WEBUI_ADMIN_PASSWORD` from `docker/.env`, or with your existing account. If no password was set, the first sign-up becomes admin, so register at once.

---

## Step 4 — Model Connections

Nothing to add. `docker/compose.webui.yml` sets the vLLM base URLs by container name (`OPENAI_API_BASE_URLS`) and disables Ollama. Only servers in the active loadout offer models.

---

## Step 5 — Verify RAG

Set in `docker/compose.webui.yml`: vectors in Qdrant (`compose.storage.yml`, Phase 09), embeddings `nomic-embed-text` from `vllm-embed`, chunk size `1000`, overlap `100`.

Test (after Phase 09): create a Knowledge Base, upload a PDF, ask a question in chat using `#knowledge-base-name`.

---

## Step 6 — Verify Image Generation

Requires ComfyUI running (the `image-studio` loadout) and at least one checkpoint downloaded.

In chat:
```
/image a red cat sitting on a wooden table, photorealistic
```

First generation may be slow as the model loads into VRAM.

---

## Step 7 — Validate

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/validate-phase05.sh"
```

`validate-phase05.sh` also checks ComfyUI on `:8188`, which only answers while the `image-studio` loadout is active.

---

## Step 8 — Configure Continue.dev (Client Machine)

Copy `configs/continue/config.yaml` to `~/.continue/config.yaml` on the client and install the extension (`code --install-extension Continue.continue`). It reaches the models at `https://ai.local/v1` with `LLM_PROXY_LAN_API_KEY` (see [stable-llm-endpoint.md](../../docs/runbooks/stable-llm-endpoint.md)).

---

## Quick Reference

```bash
# Restart Open WebUI (after changing env vars)
ssh kasemo@10.10.10.2 "docker compose -f ~/share/src/beta-workstation/docker/compose.webui.yml up -d"

# View logs
ssh kasemo@10.10.10.2 "docker logs -f open-webui"
ssh kasemo@10.10.10.2 "docker logs -f searxng"

# Test SearXNG
ssh kasemo@10.10.10.2 "curl -sf 'http://localhost:8080/search?q=test&format=json' \
  | python3 -m json.tool | head -20"
```

---

## Troubleshooting

| Symptom | Check |
|---------|-------|
| Open WebUI shows no models | Check that a loadout is active: `curl http://localhost:8800/status`; `docker logs vllm-4gpu` |
| `/image` fails | Confirm the `image-studio` loadout is active and a checkpoint is downloaded |
| Web search returns nothing | `docker logs searxng`; verify `settings.yml` is mounted correctly |
| RAG fails or returns nothing | Confirm `vllm-embed` answers on `:8003` and Qdrant is running |
| Session expires immediately | `WEBUI_SECRET_KEY` may be empty or too short — update and restart |
