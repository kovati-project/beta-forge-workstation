# Environment settings

Environment settings of the Loadout Manager, the MCP servers and the
[host scripts](#host-scripts) that
[`docker/.env.example`](../docker/.env.example) does not list as lines to fill
in (`PIPER_VOICE` is listed in both). Passwords,
keys, ports of entry, alert channels, image tags and the access settings are
described there (access also in
[security-api-access.md](security-api-access.md)).

## Setting a container variable

This applies to every section except [Host scripts](#host-scripts).

**A line in `docker/.env` alone does not set any of these variables.** The
containers do not get `docker/.env` as their environment, and no
`docker/compose.*.yml` passes these names to the service that reads them (some
other services get a variable of the same name). The exceptions are
`PIPER_VOICE`, which a `docker/.env` line does set, and the names in
[Set by compose](#set-by-compose), where the compose file fixes the value.

> **Warning: never write a password or token into a compose file.** The compose
> files are tracked by git. For these secrets, set the key in `docker/.env`,
> which loadout-manager already reads, and leave compose alone:
>
> | Instead of | Set in `docker/.env` |
> |---|---|
> | `HF_TOKEN` | `HUGGINGFACE_TOKEN` |
> | `MINIO_SECRET_KEY` | `MINIO_ROOT_PASSWORD` |
> | `POSTGRES_PASSWORD` | `POSTGRES_ADMIN_PASSWORD` |
>
> If an override really is needed, add `- NAME=${NAME:-}` (with the variable's
> name for `NAME`) under `environment:` and put the value in `docker/.env`.
> Never put the value itself in the compose file.

To change one that is not a secret, add it under `environment:` of the service in its compose file
and recreate the container:

```bash
# loadout-manager (docker/compose.loadout.yml)
bash scripts/deploy-ui.sh --docker-only
# mcp-code-exec (docker/compose.agentic.yml)
docker compose -f docker/compose.agentic.yml --profile code-exec up -d mcp-code-exec
```

That is a local change in the checkout: `git pull` refuses to overwrite it when
the file changes upstream. Values are read when the process starts, unless the
table says otherwise. A value that is not a number, or is outside a "from … to …"
range given in its row, is ignored: the default is used and a warning naming the
variable is logged (`LOADOUT_GPU_TELEMETRY_TTL` logs none).

## Loadout assistant

These fill in the OpenAI-compatible config of the assistant. A saved config
(`assistant.json`, written from the UI) wins over them, so they matter before
anything is saved and for a new config that leaves the field out. See
[loadout-assistant-providers.md](runbooks/loadout-assistant-providers.md).

| Name | What it does | Default | Valid values |
|---|---|---|---|
| `LOADOUT_ASSISTANT_BASE_URL` | Model server the assistant calls | `<VLLM_4GPU_URL>/v1`, that is `http://vllm-4gpu:8000/v1` | an `http` or `https` URL ending in `/v1`, without credentials or query |
| `LOADOUT_ASSISTANT_MODEL` | Model name sent to it | empty: the first model the server lists | a model name the server serves |

## Loadout switching and GPUs

| Name | What it does | Default | Valid values |
|---|---|---|---|
| `LOADOUT_PULL_TIMEOUT` | Seconds a switch waits for the image pull | `1800` | whole number, at least 1 |
| `LOADOUT_UP_TIMEOUT` | Seconds for `docker compose up` in a switch, and for a `docker compose` call made from the Tools page | `300` | whole number, at least 1 |
| `LOADOUT_DOWN_TIMEOUT` | Seconds for `docker compose down` in a switch | `120` | whole number, at least 1 |
| `LOADOUT_VRAM_RESERVE_GB_PER_GPU` | GiB per GPU that the activation check treats as never free (driver reservation) | `0.5` | number, 0 or more |
| `WHISPER_VRAM_GB` | GiB the activation check adds on whisper's GPU | `2.0` | number above 0 |
| `LOADOUT_GPU_COUNT` | GPUs a custom loadout may use | `4` | number from 1 to 64; a fraction is cut off |
| `LOADOUT_GPU_VRAM_GB` | GiB per GPU, the limit for a custom loadout's VRAM figure | `24` | number from 0.001 to 1000000 |
| `LOADOUT_GPU_SLOTS` | GPU slots the Monitor page shows while the GPUs cannot be read | `4` | whole number from 1 to 64 |
| `LOADOUT_GPU_TELEMETRY_TTL` | Seconds one GPU reading is reused | `1.5` | number; `0` turns the cache off |

## API, logs, alerts and voice

| Name | What it does | Default | Valid values |
|---|---|---|---|
| `API_KEYS_TOUCH_INTERVAL` | Least seconds between writes of an API key's last-used time | `60` | number; `0` writes on every use |
| `ACTIVITY_LOG_MAX_ENTRIES` | Events kept in the activity log | `500` | whole number, at least 10 |
| `ACTIVITY_LOG_MAX_BYTES` | Size limit of the activity log file | `524288` | whole number, at least 4096 |
| `ALERT_FIRING_STALE_HOURS` | While Alertmanager is unreachable, a firing alert not seen for this long is no longer listed | `8` | number from 0.001 to 1000000 |
| `VOICE_MAX_UPLOAD_MB` | Largest audio upload for transcription, in MiB | `25` | number from 0.001 to 1000000 |
| `PIPER_VOICE` | Voice used when a request names none. Set it in `docker/.env`: the compose files pass it to loadout-manager, Piper and Open WebUI | `en_US-lessac-high` | a Piper voice name |
| `LLM_PROXY_PORT` | Port of the [stable LLM address](runbooks/stable-llm-endpoint.md). Caddy, n8n, Dify and OpenHands expect 8801 | `8801` | a port from 0 to 65535; `0` turns the listener off |
| `LLM_PROXY_CONNECT_TIMEOUT` | Seconds it waits to connect to vLLM. Read on each request | `5` | number above 0 |

## Downloads and first-run setup

| Name | What it does | Default | Valid values |
|---|---|---|---|
| `HF_ENDPOINT` | Hub used to list and download model files (a mirror). The Hugging Face token is sent to it. Model search always uses `huggingface.co` | `https://huggingface.co` | base URL |
| `HF_TOKEN` | Hugging Face token of loadout-manager; wins over `HUGGINGFACE_TOKEN` in `docker/.env`, which needs no compose change | empty | a token |
| `KOVATI_CORE_STACKS` | Stacks the setup wizard brings up and checks | `compose.storage.yml,compose.auth.yml,compose.monitoring.yml,compose.webui.yml` | comma-separated compose file names in `docker/` |
| `KOVATI_SETUP_PULL_TIMEOUT` | Seconds the setup wizard waits for each stack's image pull | `3600` | whole number from 1 to 1000000 |

## MCP code execution (`mcp-code-exec`)

| Name | What it does | Default | Valid values |
|---|---|---|---|
| `CODE_EXEC_MAX_TIMEOUT` | Longest run time, in seconds, a tool call may ask for. The tool's description names it; a call that asks for more is cut to it and its result says so (`timeout_limit_seconds`) | `30` | whole number from 1 to 3600 |
| `CODE_EXEC_MAX_OUTPUT_BYTES` | Bytes kept of each of stdout and stderr | `65536` | whole number from 1 to 16777216 (16 MiB) |

## Service addresses

Where loadout-manager finds other services. The defaults are the container names
on the Docker networks; change one only when a service runs somewhere else.

| Name | Default |
|---|---|
| `VLLM_PAIR_A_URL` | `http://vllm-pair-a:8000` |
| `VLLM_PAIR_B_URL` | `http://vllm-pair-b:8000` |
| `VLLM_4GPU_URL` | `http://vllm-4gpu:8000` |
| `VLLM_EMBED_URL` | `http://vllm-embed:8000` |
| `VLLM_HUIHUI_URL` | `http://vllm-huihui:8000` |
| `VLLM_HUIHUI_CODER_URL` | `http://vllm-huihui-coder:8000` |
| `VLLM_HUIHUI_FP8_URL` | `http://vllm-huihui-fp8:8000` |
| `VLLM_HUIHUI_CODER_FP8_URL` | `http://vllm-huihui-coder-fp8:8000` |
| `PROMETHEUS_URL` | `http://prometheus:9090` |
| `QDRANT_URL` | `http://qdrant:6333` |
| `MINIO_ENDPOINT` (`host:port`, no scheme) | `minio:9000` |
| `MINIO_ACCESS_KEY` | `admin` |
| `MINIO_SECRET_KEY` | `MINIO_ROOT_PASSWORD` from `docker/.env` |
| `POSTGRES_HOST` | `postgres` |
| `POSTGRES_PORT` (whole number from 1 to 65535) | `5432` |
| `POSTGRES_USER` | `admin` |
| `POSTGRES_PASSWORD` | `POSTGRES_ADMIN_PASSWORD` from `docker/.env` |

## File locations

Paths inside the loadout-manager container. A new path has to be on a mounted,
writable volume (for state: under `/data/loadout-manager`), or the file is lost
when the container is recreated. Changing one does not move the existing file.

| Name | Holds | Default |
|---|---|---|
| `LOADOUT_STATE_PATH` | active loadout | `/data/loadout-manager/state.json` |
| `LOADOUT_SCHEDULE_PATH` | loadout schedule | `schedule.json` next to the state file |
| `LOADOUT_CUSTOM_PROFILES_PATH` | custom loadouts | `/data/loadout-manager/custom-profiles.yaml` |
| `LOADOUT_ASSISTANT_CONFIG_PATH` | assistant configs and their keys | `/data/loadout-manager/assistant.json` |
| `API_KEYS_FILE` | API keys (hashed) | `/data/loadout-manager/api_keys.json` |
| `SECRET_ROTATIONS_PATH` | when each secret was rotated | `/data/loadout-manager/secret_rotations.json` |
| `ACTIVITY_LOG_PATH` | activity log | `/data/loadout-manager/activity.jsonl` |
| `ALERT_HISTORY_PATH` | alert history | `/data/loadout-manager/alert-history.json` |
| `STACK_PREVIOUS_IMAGES_PATH` | images to roll back to | `/data/loadout-manager/stack-previous-images.json` |
| `ALERTMANAGER_CONFIG` | live Alertmanager config; Alertmanager has to read the same file | `/data/loadout-manager/alertmanager/alertmanager.yml` |
| `LOADOUT_MODELS_ROOT` | models the Models tab scans | `/data/models` |
| `LOADOUT_CHECKPOINTS_ROOT` | checkpoints it scans | `/data/checkpoints` |

## Host scripts

`scripts/start-all.sh`, `update.sh`, `update-system.sh` and the other scripts
that source `scripts/lib/loadout-state.sh` run on the host. They take these from
the environment only: export them in the shell that runs the script (with
`sudo`, write `sudo NAME=value bash scripts/...`). A line in `docker/.env` or in
a compose file does not set them, and a systemd unit does not see your shell's
exports.

| Name | What it does | Default | Valid values |
|---|---|---|---|
| `LOADOUT_API` | Address of the Loadout Manager API | `http://localhost:8800` | base URL |
| `LOADOUT_STATE_FILE` | State file read while the API does not answer | `/data/loadout-manager/state.json` | a path on the host |
| `LOADOUT_STOP_WAIT` | Seconds to wait for a stop of the loadout to finish | `420` | whole number of up to six digits. Anything else gives a warning and `420` |
| `LOADOUT_PROFILES_FILE` | Profiles file used to see which GPUs a loadout takes | `loadout-manager/profiles.yaml` in the checkout | a path on the host |
| `LOADOUT_RESUME_FILE` | Records the loadout to start again after a reboot | `.resume-loadout` in the checkout's `scripts/` folder | a path on the host, the same for the script that writes it and `start-all.sh` |
| `DIFY_START_TIMEOUT` | Longest `start-all.sh` spends starting Dify when `DIFY_AT_BOOT=true` (in `docker/.env`); never more than the boot unit's time limit leaves | `300` | whole number of seconds from 1 to 3600. Anything else gives a warning and `300` |

**The state file has two names.** The container writes `LOADOUT_STATE_PATH`
([File locations](#file-locations)); the host scripts read `LOADOUT_STATE_FILE`.
If you move the file, change both.

`LOADOUT_API_KEY` and `LOADOUT_SWITCH_WAIT` are described in
[`docker/.env.example`](../docker/.env.example).

`scripts/overseer.py`, the client of the OpenHands overseer, runs on any machine
and also takes its settings from the environment:

| Name | What it does | Default | Valid values |
|---|---|---|---|
| `OVERSEER_TOKEN` | Bearer token of the overseer API: the value of `OVERSEER_API_TOKEN` on the workstation | none; required | the token |
| `OVERSEER_URL` | Address of the overseer API | `https://overseer.ai.local` | base URL |
| `OVERSEER_CA_FILE` | Certificate to verify it with, when Caddy's internal root is not in the system trust store | the system trust store | a path to a PEM file |

See [the overseer runbook](runbooks/openhands-overseer.md).

## Internal

Read by the code, but not meant to be changed:

| Name | Default | Why leave it |
|---|---|---|
| `MCP_PORT` (`mcp-code-exec`) | `3102` | the port is also fixed in loadout-manager and in `MCP_ALLOWED_HOSTS`. Read as a whole number from 1 to 65535 |
| `BACKUP_HELPER_IMAGE` | `loadout-manager:latest` | the image the backup API runs `scripts/backup.sh` in; it has to hold what that script needs |
| `SYSTEMD_UNIT_DIR` | `/etc/systemd/system` | where the backup API looks for the timer unit; `scripts/install-backup-timer.sh` decides where that is |

## Set by compose

The compose file gives these a value, so change it there.

| Name | Value in compose |
|---|---|
| `LOADOUT_LANGFUSE_URL` | `http://langfuse:3000` (not `LANGFUSE_URL`, which is the browser address) |
| `ALERTMANAGER_URL` | `http://alertmanager:9093` |
| `WHISPER_URL` | `http://whisper:8000` |
| `PIPER_URL` | `http://piper-openai:8000` |
| `MCP_HOST` | `mcp-{name}`; `{name}` becomes `filesystem`, `browser`, `code-exec` or `fetch` |
