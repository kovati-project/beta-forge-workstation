# Loadout Manager API reference

Every HTTP route of the Loadout Manager. How to sign in, what the roles are and which
error shapes to expect: [security-api-access.md](security-api-access.md). Request and
response schemas are served by the running app at `/openapi.json` (browsable at `/docs`).

**Access** applies when sign-in is on (`LOADOUT_REQUIRE_AUTH=true`):

- `open`: no key or sign-in needed.
- `signed in`: an API key or an Authentik sign-in.
- `admin`: the admin role on top of that.

Live status is also pushed over the WebSocket `/ws`, which needs sign-in when it is on.

`loadout-manager/tests/test_api_reference.py` fails if a route or its access level here
differs from the app, so update this page with the route.

## core

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/` | open | The web UI. |
| POST | `/activate/{profile_name}` | admin | Activate a profile (background task). |
| GET | `/health` | open | Health check with GPU info. |
| GET | `/loadouts` | open | List all available loadout profiles. |
| POST | `/loadouts` | admin | Create a custom loadout. |
| GET | `/loadouts/catalog` | signed in | Services a custom loadout can use, with the GPUs each reserves. |
| DELETE | `/loadouts/{name}` | admin | Delete a custom loadout. |
| PUT | `/loadouts/{name}` | admin | Change a custom loadout. Send the `version` from `GET /loadouts` to avoid overwriting a newer change. |
| GET | `/metrics` | open | Prometheus scrape endpoint (text exposition format). |
| GET | `/schedule` | signed in | List scheduled loadout switches. |
| POST | `/schedule` | admin | Schedule a loadout switch. |
| DELETE | `/schedule/{entry_id}` | admin | Delete a scheduled switch. |
| GET | `/status` | open | Get current system and profile status. |
| POST | `/stop` | admin | Stop all managed services (background task, as /activate is: tearing down three stacks can take minutes). |

## activity

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/activity` | open | Get the last N activity log entries, newest first. |

## admin

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/admin/auth-logs` | admin | Recent authentication events (login, failed login, logout, application authorisation) from Authentik's event log, newest first. |
| GET | `/api/admin/groups` | admin | List Authentik groups (the roles that can be assigned to users). |
| GET | `/api/admin/oauth2-apps` | admin | OAuth2 providers configured in Authentik, with the application each serves. |
| GET | `/api/admin/security-policies` | admin | The access policy this API enforces, read from its live configuration. |
| GET | `/api/admin/status` | admin | Check that the admin API is usable: Authentik is live AND we hold a token. |
| GET | `/api/admin/users` | admin | List every Authentik user (all pages), each with its group names. |
| POST | `/api/admin/users` | admin | Create a new user in Authentik, optionally in some groups. |
| DELETE | `/api/admin/users/{user_id}` | admin | Delete a user from Authentik. |
| GET | `/api/admin/users/{user_id}` | admin | Get one Authentik user, with its group names. |
| PATCH | `/api/admin/users/{user_id}` | admin | Update a user in Authentik (email, name, active status, group membership). |
| POST | `/api/admin/users/{user_id}/demote` | admin | Remove the user from every Authentik superuser group (refused for the last admin). |
| POST | `/api/admin/users/{user_id}/promote` | admin | Make the user an admin by adding them to the Authentik superuser group. |

## alerts

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/alerts` | signed in | Return currently firing alerts. |
| GET | `/api/alerts/channels` | signed in | Which off-box notification channels are enabled, and how the last delivery went. |
| POST | `/api/alerts/channels/test` | admin | Send a test notification to every enabled channel (one attempt, so a failure is reported here instead of being retried in the background). |
| GET | `/api/alerts/history` | signed in | Return alerts recorded by the webhook over the last HISTORY_DAYS days. |
| POST | `/api/alerts/webhook` | open | Alertmanager webhook receiver (payload version 4). |

## assistant

| Method | Path | Access | What it does |
|---|---|---|---|
| POST | `/api/assistant/chat` | admin | One user turn: body.messages is the [{role, content}] history, last one from the user. |
| GET | `/api/assistant/config` | signed in | The active config (the key as `api_key_set` only) and a summary of all. |
| PUT | `/api/assistant/config` | admin | Edit the active assistant config. |
| GET | `/api/assistant/configs` | signed in | List the saved assistant configs. |
| POST | `/api/assistant/configs` | admin | Create a named config: {name, provider?, ...fields, activate?}. |
| POST | `/api/assistant/configs/test` | admin | Test what POST /api/assistant/configs with this body would store, before the config exists. |
| DELETE | `/api/assistant/configs/{name}` | admin | Delete a saved assistant config. |
| PUT | `/api/assistant/configs/{name}` | admin | Change a saved assistant config. |
| POST | `/api/assistant/configs/{name}/activate` | admin | Make a saved config the one the assistant uses. |
| POST | `/api/assistant/configs/{name}/test` | admin | Test what PUT /api/assistant/configs/{name} with this body would store. |
| POST | `/api/assistant/confirm` | admin | Run a switch or stop the assistant proposed, after the user confirmed it in the UI. |
| GET | `/api/assistant/discover` | signed in | Local vLLM chat servers that answer /v1/models right now. |
| POST | `/api/assistant/dismiss` | admin | Forget a proposal the user declined. |
| POST | `/api/assistant/test` | admin | Test the active config, or the active config with body's fields applied. |

## auth

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/auth/status` | open | Whether Authentik answers, as itself. |

## backup

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/backup/config` | signed in | Read the backup settings. |
| PATCH | `/api/backup/config` | admin | Change the backup settings. |
| GET | `/api/backup/history` | signed in | The last `n` runs, newest first; `n` is 1..MAX_HISTORY_RUNS, else 422. 503 `{"detail": {"message": RUNS_MISSING or RUNS_UNREADABLE}}` when the backup folder is missing or cannot be listed: an empty list would read as "no backups yet". |
| GET | `/api/backup/job` | signed in | The last backup started from the API (since it started): status, result and the last `n` log lines (0..MAX_DESCRIBE_LINES, else 422; 0: none). |
| GET | `/api/backup/job/stream` | signed in | The last backup's output (SSE) from its first line, live while it runs: how a page opened during a run, or reloaded, attaches to it. 404 if none has run. |
| POST | `/api/backup/restore/{backup_id}` | admin | Restore a backup run. |
| POST | `/api/backup/run` | admin | Start scripts/backup.sh and stream its output (SSE). |
| DELETE | `/api/backup/{backup_id}` | admin | Delete a backup run. |

## config

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/config` | admin | Return all user-configurable settings (sensitive values masked). 503 when docker/.env cannot be read. |
| PATCH | `/api/config/{key}` | admin | Update a single user-configurable setting and apply it. |

## keys

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/keys` | admin | List all API keys (metadata only; the key itself is never returned). |
| POST | `/api/keys` | admin | Same as /keys/generate with a JSON body (what the API Keys page sends). |
| POST | `/api/keys/bootstrap` | open | Create an admin API key while there is none, so enforcement can be enabled without a lockout and undone without editing files. |
| POST | `/api/keys/generate` | admin | Generate and persist a new API key. |
| DELETE | `/api/keys/{name}` | admin | Delete an API key permanently. |
| POST | `/api/keys/{name}/touch` | admin | Update the last_used timestamp for a key. |

## mcp

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/mcp/servers` | signed in | List all configured MCP servers with live health status. |
| GET | `/api/mcp/servers/{name}/tools` | signed in | Retrieve the tool list from a running MCP server. |
| POST | `/api/mcp/test` | admin | Test connection to a named MCP server and return capabilities (name as query param). |
| POST | `/api/mcp/{name}/test` | admin | Same as POST /mcp/test; the form the UI's Expose page calls (accepts 'mcp-<name>'). |

## metrics

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/metrics/containers` | open | Per-container memory and CPU (cAdvisor via Prometheus) plus restart count and OOM state (Docker). |
| GET | `/api/metrics/gpu` | open | Per-GPU live telemetry: VRAM, utilization, temp, power. |
| GET | `/api/metrics/gpu/history` | signed in | Utilization, VRAM, temperature and power per GPU over the last `range`. |
| GET | `/api/metrics/system` | open | System metrics via psutil + nvml. |
| GET | `/api/metrics/system/history` | signed in | CPU, RAM and storage (percent) over the last `range`, from node-exporter. |

## models

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/models/hf/search` | signed in | Search the Hugging Face Hub so a repo id does not have to be known up front. |
| POST | `/api/models/load-lora` | admin | Not implemented. |
| GET | `/api/models/local` | signed in | Models already on disk under the models and checkpoints roots. |
| POST | `/api/models/local/register` | admin | Link an on-disk HF-format model into VLLM_MODEL_DIR as `name`. |
| POST | `/api/models/vllm/activate` | admin | Point a vLLM slot symlink at a model directory in VLLM_MODEL_DIR. |
| POST | `/api/models/vllm/download` | admin | Download a HuggingFace model into /data/models/vllm/<local_name>. |
| POST | `/api/models/vllm/download/cancel` | admin | Stop the running download. |
| GET | `/api/models/vllm/download/status` | signed in | Return the current download state: `status` (running, cancelling, done, cancelled, error), byte and file totals with `percent`, and per file `bytes_done`. |
| DELETE | `/api/models/vllm/incomplete/{name}` | admin | Delete a partial download from the vLLM model directory. |
| GET | `/api/models/vllm/local` | signed in | List model directories in /data/models/vllm and current slot assignments. |
| GET | `/api/models/vllm/models` | signed in | List models served by vLLM. |

## network

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/network` | signed in | Network configuration as it is now: the Caddy container state from Docker, the routes Caddy is configured to serve (read from its admin API), WireGuard from `wg`, and the interfaces psutil sees. |
| PATCH | `/api/network` | admin | Kept only for UI bundles from before #218, cached in a browser, which still send {"jumpbox_ip": ...}. |

## operations

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/operations/alert-routing` | signed in | Read the current AlertManager routing configuration. |
| PATCH | `/api/operations/alert-routing` | admin | Patch the AlertManager routing config and reload it. |
| POST | `/api/operations/backup` | admin | Run a backup now: the same run as POST /api/backup/run (scripts/backup.sh in a helper container), with the same SSE stream, 409 while one is running and 503 when the host repo path is unknown. |
| GET | `/api/operations/diagnostics` | signed in | Run system diagnostics: each check is measured now, or reported as failing. |
| GET | `/api/operations/health` | signed in | System health, from what can be measured here. |
| GET | `/api/operations/logs` | signed in | Recent log lines of a compose service's container, newest first. |
| POST | `/api/operations/restart-service` | admin | Recreate one service's container (`up -d --force-recreate --no-deps`). |
| GET | `/api/operations/runbook` | signed in | Operations runbook, generated from profiles.yaml and the compose files. |
| GET | `/api/operations/services` | signed in | Status of every service defined in the compose files, from Docker. |
| POST | `/api/operations/system-update` | admin | Not available from the API (501). |

## secrets

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/secrets` | admin | Platform-managed secrets present in docker/.env (names only, never values). |
| POST | `/api/secrets/rotate-all` | admin | Rotate every rotatable platform-managed secret present in docker/.env. 503, with nothing written, when Docker does not answer. |
| POST | `/api/secrets/{key}/rotate` | admin | Rotate one platform-managed secret and recreate its running consumers. 503, with nothing written, when Docker does not answer. |

## services

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/services` | open | List all managed services with their status. |
| GET | `/api/services/{name}` | signed in | Get details for a specific service. 503 as for GET /services when Docker cannot be queried. |
| GET | `/api/services/{name}/logs` | signed in | Get last N log lines for a service (1..MAX_LOG_LINES, else 400). 503 as for GET /services when Docker cannot be queried. |
| GET | `/api/services/{name}/logs/stream` | signed in | Stream logs for a service (SSE). |
| POST | `/api/services/{name}/start` | admin | Start a service via Docker SDK (fast, no path-resolution issues). |
| POST | `/api/services/{name}/stop` | admin | Stop a service via Docker SDK. |

## setup

| Method | Path | Access | What it does |
|---|---|---|---|
| POST | `/api/setup/complete` | admin | Mark setup as complete. |
| DELETE | `/api/setup/completion-flag` | admin | Delete completion flag to allow re-run. |
| POST | `/api/setup/generate-secrets` | admin | Generate every platform secret that docker/.env does not have yet. |
| GET | `/api/setup/network` | signed in | The saved network choice, for the wizard to show (on unless switched off). |
| POST | `/api/setup/network` | admin | Configure network and WireGuard. |
| POST | `/api/setup/probe` | admin | Probe hardware and return configuration. |
| POST | `/api/setup/provision` | admin | Pull the images of every stack (SSE stream). |
| GET | `/api/setup/provision/job` | signed in | The last image pull started from the wizard: status, result and the last `n` lines (0..MAX_DESCRIBE_LINES, else 422; 0: none). |
| POST | `/api/setup/recommend` | admin | Recommend a loadout the found GPUs can start and are large enough for, and whose model server DISABLED_SERVICES does not list, else idle. |
| GET | `/api/setup/status` | open | Check if setup is complete (see _setup_state for how it is decided). |
| POST | `/api/setup/validate` | admin | Check that the platform is actually up (SSE stream). |

## stack

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/stack/images` | signed in | List every container, by name, with the image it was started from. |
| POST | `/api/stack/rollback/{service}` | admin | Put a service back on the image it ran before the last update that changed it. |
| POST | `/api/stack/update` | admin | Pull the latest images, then apply them, and stream the output (SSE). |
| GET | `/api/stack/update/job` | signed in | The last image update started since loadout-manager started: status, result and the last `n` log lines (0..MAX_DESCRIBE_LINES, else 422; 0: none). |
| GET | `/api/stack/update/job/stream` | signed in | The last update's output (SSE) from the first line still kept, live while it runs. 404 when there is none. |

## storage

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/storage/buckets` | signed in | List all MinIO buckets with sizes. |
| GET | `/api/storage/detail` | signed in | Get verbose detail for a specific collection. |
| DELETE | `/api/storage/file` | admin | Delete a file or directory under datasets/ or outputs/ that no running container has mounted. |
| GET | `/api/storage/list` | signed in | List files in a data directory (READABLE_ROOTS). |
| GET | `/api/storage/preview` | signed in | Preview the first N lines of a file in a data directory, reading at most PREVIEW_MAX_BYTES of it. |
| GET | `/api/storage/summary` | signed in | Get full storage summary: partitions + all collections. |

## traces

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/traces` | signed in | Get LLM traces from Langfuse, newest first. |

## training

| Method | Path | Access | What it does |
|---|---|---|---|
| POST | `/api/training/export` | admin | Not implemented: nothing is exported. |
| POST | `/api/training/start` | admin | Not implemented: no job is launched. |
| GET | `/api/training/status` | open | Training status is not tracked: this API starts no jobs, so it cannot say whether one is running. |
| POST | `/api/training/stop` | admin | Not implemented: no job is stopped. |

## vectors

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/vectors/collections` | signed in | List the Qdrant collections as {"collections": [{name, count, dimension}]}. |
| DELETE | `/api/vectors/collections/{name}` | admin | Delete a Qdrant collection and all its points (admin only when enforcement is on; the UI asks for the name to be typed first). |
| POST | `/api/vectors/search` | signed in | Search vectors in a collection. |

## version

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/version` | signed in | The running version. |

## voice

| Method | Path | Access | What it does |
|---|---|---|---|
| GET | `/api/voice/models` | signed in | Whisper models currently loaded on the GPU. |
| GET | `/api/voice/status` | signed in | Check Whisper and Piper availability. |
| POST | `/api/voice/synthesize` | signed in | Synthesize speech (WAV) using Piper via the OpenAI-compatible adapter. |
| POST | `/api/voice/transcribe` | signed in | Transcribe audio file using Whisper. |
| GET | `/api/voice/voices` | signed in | List Piper voices as {name: {languages, description}}. |
