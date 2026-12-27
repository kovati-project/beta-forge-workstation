# Phase 05 — Open WebUI

**Services:** Open WebUI (`:3000`), SearXNG (`:8080`, loopback only)  
**Compose file:** `docker/compose.webui.yml`  
**Scripts:** `deploy-phase05.sh`, `validate-phase05.sh`

---

## Prerequisites

- [ ] Phase 03 deployed: `vllm-4gpu` serves `qwen3.8-27b` on `:8002` and `vllm-embed` serves `nomic-embed-text` on `:8003` (the deploy script exits otherwise)
- [ ] `docker/.env` exists (`bash scripts/init-secrets.sh`)
- [ ] The workstation checkout `~/share/src/beta-workstation` is up to date (`git pull --ff-only`)

**Browser steps that use `https://*.ai.local` need phase 13 first.** Only `deploy-phase13.sh` deploys Caddy, which serves those names. Do those steps after phase 13, once the client resolves the names and trusts Caddy's root CA and the Authentik forward-auth provider is in domain-level mode (no script sets that): [caddy-subpaths.md, "One-time host steps"](../../docs/runbooks/caddy-subpaths.md#one-time-host-steps) and [authentik-https.md](../../docs/runbooks/authentik-https.md).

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

Sign in as `WEBUI_ADMIN_EMAIL` (default `admin@kovati.local`) with the initial `WEBUI_ADMIN_PASSWORD` from `docker/.env`, or with your existing account. If no password was set, the first sign-up becomes admin, so register at once. After that, `ENABLE_SIGNUP=false` in `docker/compose.webui.yml` turns sign-up off: an admin creates further accounts in Admin Panel → Users.

---

## Step 4 — Model Connections

Nothing to add. `docker/compose.webui.yml` sets the vLLM base URLs by container name (`OPENAI_API_BASE_URLS`) and disables Ollama. Only servers in the active loadout offer models.

---

## Step 5 — Verify RAG

Set in `docker/compose.webui.yml`: vectors in Qdrant (`compose.storage.yml`, Phase 09), embeddings `nomic-embed-text` from `vllm-embed`, chunk size `1000`, overlap `100`.

Test (after Phase 09): create a Knowledge Base, upload a PDF, ask a question in chat using `#knowledge-base-name`.

---

## Step 6 — Verify Image Generation

Requires ComfyUI running (the `image-studio` loadout) and at least one checkpoint downloaded. Stop the active loadout before activating it: the manager refuses (409) `image-studio` while `inference-4gpu` is active. This needs Phase 06.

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

`image-studio` chats through `vllm-pair-b`, not `qwen3.8-27b` ([Phase 04, Step 2](phase04-image-inference.md)). Fill the Pair B slot first, or Open WebUI has no chat model (same link). To go back, run the same steps with `inference-4gpu`. Rembg (`:8190`) also stays down after a stop, and `inference-4gpu` does not start it: `bash scripts/deploy-phase04.sh` on the workstation brings it back.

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

`validate-phase05.sh` checks `vllm-4gpu` and `vllm-embed` when the active loadout has them, and also when the Loadout Manager does not say what should run (it is not deployed yet, or no loadout is active). Every other `vllm-*` service of the active loadout must have a healthy container: one that is still loading its model fails too. During a loadout switch it fails; run it again.

`validate-phase05.sh` checks ComfyUI on `:8188`, and lists the `/image` manual check, only while ComfyUI is running. When it is not running, the script fails if the active loadout has it. Otherwise it prints a `SKIP` line: activate the `image-studio` loadout (Step 6) and run it again.

---

## Step 8 — Configure Continue.dev (Client Machine)

This needs phase 13 (Caddy serves `https://ai.local`).

1. Create the LAN key. `init-secrets.sh` does not generate it. On the workstation, run `openssl rand -hex 32` and add the result to `~/share/src/beta-workstation/docker/.env` as `LLM_PROXY_LAN_API_KEY=<key>` (no restart needed).
2. On the client, make `ai.local` resolve to the workstation and trust Caddy's root CA (Continue may also need `NODE_EXTRA_CA_CERTS=<root.crt>`).
3. Copy `configs/continue/config.yaml` to `~/.continue/config.yaml`, and put the key in `~/.continue/.env` as `KOVATI_LLM_API_KEY=<key>`.
4. Install the extension: `code --install-extension Continue.continue`.

Details: [stable-llm-endpoint.md, "LAN clients"](../../docs/runbooks/stable-llm-endpoint.md).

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
