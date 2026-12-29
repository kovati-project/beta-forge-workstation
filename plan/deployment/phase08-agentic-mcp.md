# Phase 08 — Agentic Workflows & MCP

**Services:** n8n (`:5678`), MCP filesystem (`:3100`), MCP browser (`:3101`), MCP code-exec (`:3102`, off unless `ENABLE_MCP_CODE_EXEC=1`), MCP fetch (`:3103`). The four MCP servers are not published on the host: Docker network only, one bearer token per server (`MCP_<SERVER>_TOKEN`, docs/runbooks/mcp-client-access.md)  
**Optional:** Dify (`https://dify.ai.local` through Caddy; `:3010` is loopback only, #369; started by naming its services)  
**Compose file:** `docker/compose.agentic.yml`  
**Scripts:** `setup-phase08.sh`, `deploy-phase08.sh`, `validate-phase08.sh`

---

## Prerequisites

- [ ] Phase 05 deployed — Open WebUI running at `:3000`
- [ ] Phase 06 deployed — Loadout Manager running at `:8800`
- [ ] Phase 07 storage created (`scripts/setup-storage-phase07.sh`): it makes `/data/n8n` owned by uid 1000, which n8n runs as
- [ ] The workstation checkout `~/share/src/beta-workstation` is up to date (`git pull --ff-only`)
- [ ] ≥5GB free disk space for n8n data volume

**Browser steps that use `https://*.ai.local` need phase 13 first.** Only `deploy-phase13.sh` deploys Caddy, which serves those names. Do those steps after phase 13, once the client resolves the names and trusts Caddy's root CA and the Authentik forward-auth provider is in domain-level mode (no script sets that): [caddy-subpaths.md, "One-time host steps"](../../docs/runbooks/caddy-subpaths.md#one-time-host-steps) and [authentik-https.md](../../docs/runbooks/authentik-https.md).

---

## Step 1 — Run Setup

Creates `/data/n8n-credentials/` and `/data/n8n-workflows/`, each with reference notes.

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/setup-phase08.sh"
```

---

## Step 2 — n8n Encryption Key

Nothing to set. n8n creates its own key in `/data/n8n/config` on first start, and `compose.agentic.yml` does not pass one. **Back that file up** (`scripts/backup.sh`): without it the stored credentials cannot be read.

---

## Step 3 — Deploy

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/deploy-phase08.sh"
```

Starts n8n and the filesystem, fetch and browser MCP servers (code-exec only with `ENABLE_MCP_CODE_EXEC=1`; `DISABLED_SERVICES` is honoured). Dify is not started (see "Deploy Dify" below). The script creates `/data/n8n-files` and the folders `mcp-filesystem` serves (`/data/{documents,datasets,outputs,notebooks}`), adds missing MCP tokens to `docker/.env`, builds the MCP images from `docker/mcp/` (`up -d --build`) and waits for n8n.

---

## Step 4 — Create n8n Owner Account

Open `https://ai.local/n8n/` in a browser (port 5678 is loopback only, #474).

n8n requires an owner account on first launch. Create one — this is the admin account for all workflow management.

---

## Step 5 — Configure n8n AI Integration

n8n reaches the models through the [stable LLM endpoint](../../docs/runbooks/stable-llm-endpoint.md), which follows the active loadout:

| Field | Value |
|-------|-------|
| Provider | OpenAI |
| Base URL | `http://loadout-manager:8801/v1` |
| Model | `kovati-chat` |
| API Key | `LLM_PROXY_API_KEY` from `docker/.env`; any non-empty string if unset |

---

## Step 6 — Add n8n Credentials

In n8n: **Settings → Credentials → Add Credential**

| Name | Type | Configuration |
|------|------|---------------|
| Kovati LLM | OpenAI API | As in Step 5 |
| Loadout Manager | HTTP Header Auth | Base URL: `http://10.10.10.2:8800` |
| ComfyUI | HTTP Header Auth | Base URL: `http://comfyui:8188` (only while the `image-studio` loadout is active) |
| Workstation SSH | SSH | Host: `10.10.10.2`, User: `kasemo`, key-pair auth |

Add GitHub, Slack, or other credentials as needed for your workflows.

---

## Step 7 — Build First Workflow: Health Monitor

In n8n: **Workflows → Create New**

Recommended first workflow to verify the full stack:

```
Cron Trigger (every 5 min)
  └─ HTTP Request → GET http://10.10.10.2:8800/status
       └─ IF node → gpus[0].temp_c > 85
            ├─ true  → Notification (Slack / email / write to file)
            └─ false → No-op
```

Test with **Execute Workflow** (manual trigger) before activating on schedule.

---

## Step 8 — Connect the MCP Servers to Open WebUI (Optional)

This lets a chat in Open WebUI use the MCP tools. Open WebUI connects to the servers itself; nothing is installed. These steps come from the source of the pinned `v0.13.5` and have not been clicked through on a running workstation.

1. Sign in to Open WebUI (Phase 05) as an admin and open **Admin Settings > Integrations**
2. Next to **External Tool Servers** select **+**, and set the type to `MCP Streamable HTTP`
3. Enter the server's URL (for example `http://mcp-filesystem:3100/mcp`), choose **Auth** `Bearer` and paste that server's token from `docker/.env` (`MCP_FILESYSTEM_TOKEN`)
4. Check the connection, save, and repeat for each server you want
5. In a chat, select **+** below the message box, then **Tools**, and switch the connection on

The URLs and token names of all four servers, who may use a connection, and why not to combine `filesystem` with `fetch`, `browser` or Web Search in one chat: [mcp-client-access.md, "Open WebUI"](../../docs/runbooks/mcp-client-access.md#open-webui). Read it before you grant a connection to other users. If you once pasted the old MCP pipe into Open WebUI, [delete it](../../docs/runbooks/mcp-client-access.md#remove-the-old-mcp-pipe).

---

## Step 9 — Validate

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && bash scripts/validate-phase08.sh"
```

Manual checks are listed at the end.

---

## Deploy Dify (Optional)

Dify is heavier than n8n (API, workers, web, plugin daemon, sandbox, Postgres, Redis). Only deploy if you need its visual multi-step RAG pipeline builder.

```bash
ssh kasemo@10.10.10.2 "cd ~/share/src/beta-workstation && docker compose -f docker/compose.agentic.yml up -d \
  dify-api dify-worker dify-beat dify-web dify-plugin-daemon dify-sandbox dify-ssrf-proxy dify-db dify-redis"
```

Access at `https://dify.ai.local` (Caddy, Authentik sign-in). Port 3010 is bound to `127.0.0.1` (#369), so `http://10.10.10.2:3010` is refused from other machines. Create the admin account at once: `https://dify.ai.local/install` asks for `DIFY_INIT_PASSWORD` (`docker/.env`) first. Then configure a model provider:
- **Settings → Model Providers → OpenAI Compatible**
- Base URL: `http://loadout-manager:8801/v1`, model `kovati-chat`, API key as in Step 5

---

## Reference Workflow Patterns

| Pattern | Trigger | What It Does |
|---------|---------|--------------|
| Health Monitor | Cron (5 min) | Poll Loadout Manager `/status`, alert if GPU temp > 85°C |
| Training Pipeline | Webhook | Stop the active loadout → activate `training-lora-text` (starts Axolotl) → wait until the switch is done, then until the container exits → notify with its exit code |
| Content Generation | Webhook | While `image-studio` is active: enhance prompt via `kovati-chat` → queue ComfyUI (upscale there) → save |
| RAG Ingestion | File watcher | Watch `/files/inbox` (`/data/n8n-files/inbox` on the host) → chunk → embed → Qdrant upsert |
| Dataset Curation | File watcher | Quality check (not `kovati-chat`, it takes no images) → copy to `/data/datasets/images/raw/` over SSH → tag in Label Studio |

---

## Quick Reference

```bash
# Check service status
ssh kasemo@10.10.10.2 "docker ps --filter name=n8n --filter name=mcp"

# Restart n8n (after changing compose env vars)
ssh kasemo@10.10.10.2 "docker compose -f ~/share/src/beta-workstation/docker/compose.agentic.yml \
  up -d n8n"

# View n8n logs
ssh kasemo@10.10.10.2 "docker logs -f n8n"

# View MCP server logs
ssh kasemo@10.10.10.2 "docker logs -f mcp-filesystem"

# Test the MCP endpoints. None is published on the host and all need the bearer
# token (#138, #164); validate-phase08.sh checks 200 with the token and 401
# without it from inside each container
ssh kasemo@10.10.10.2 "bash ~/share/src/beta-workstation/scripts/validate-phase08.sh"

# Stop all agentic services (stop, not down: the stack holds databases)
ssh kasemo@10.10.10.2 "docker compose -f ~/share/src/beta-workstation/docker/compose.agentic.yml stop"
```

---

## Troubleshooting

| Symptom | Check |
|---------|-------|
| n8n won't start | Check `docker logs n8n`. Its data and key are in `/data/n8n`; do not delete it |
| n8n can't reach the model | Check that a loadout is active (the endpoint answers 503 `no_active_model` otherwise) |
| Open WebUI cannot connect to an MCP server | The URL must use the container name and port (the server refuses another Host), and the key must be that server's token. See `docker logs` of the server |
| MCP server not responding | `docker logs mcp-filesystem` (or whichever). The images are built locally from `docker/mcp/` (`kovati/mcp-*` tags in `compose.agentic.yml`) and install nothing at start; a server refuses to start without its token (`MCP_<SERVER>_TOKEN`, else `MCP_AUTH_TOKEN`) |
| Webhook URL wrong in n8n UI | Verify `WEBHOOK_URL=https://ai.local/n8n/` in compose file |
| MCP filesystem permission denied | It serves only `/data/documents`, `/data/datasets`, `/data/outputs` and `/data/notebooks`, each mounted read-only, in a read-only container; nothing else under host `/data` is visible to it. Write access needs a changed volume mount |
| Dify fails to start | Ensure `dify-db` and `dify-redis` start before `dify-api`; check `docker logs dify-api` |
| n8n credentials unreadable | `/data/n8n/config` was lost or replaced; restore it from a backup |
