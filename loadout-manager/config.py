"""Configuration and shared utilities for Kovati OS backend."""

import logging
import os
from enum import Enum
from pathlib import Path
from typing import Dict

# Paths
BASE_DIR = Path(__file__).parent.parent
DOCKER_DIR = BASE_DIR / "docker"
CONFIG_DIR = BASE_DIR / "configs"
DATA_DIR = Path("/data")
STATIC_DIR = BASE_DIR / "loadout-manager" / "static"

# Service discovery
SERVICE_MAP = {
    "vllm-pair-a": "vllm-pair-a",
    "vllm-pair-b": "vllm-pair-b",
    "vllm-4gpu": "vllm-4gpu",
    "vllm-embed": "vllm-embed",
    "vllm-huihui": "vllm-huihui",
    "vllm-huihui-coder": "vllm-huihui-coder",
    "vllm-huihui-fp8": "vllm-huihui-fp8",
    "vllm-huihui-coder-fp8": "vllm-huihui-coder-fp8",
    "open-webui": "open-webui",
    "axolotl": "axolotl",
    "kohya": "kohya",
    "comfyui": "comfyui",
    "invokeai": "invokeai",
    "rembg": "rembg",
    "whisper-stt": "whisper",
    "piper-tts":   "piper",
    "n8n": "n8n",
    "mcp-filesystem": "mcp-filesystem",
    "mcp-browser": "mcp-browser",
    "mcp-code-exec": "mcp-code-exec",
    "mcp-fetch": "mcp-fetch",
    # In front of and behind mcp-browser and mcp-fetch (#68).
    "mcp-relay": "mcp-relay",
    "mcp-egress": "mcp-egress",
    "qdrant": "qdrant",
    "minio": "minio",
    "postgres": "postgres",
    # Authentik's cache. Its compose service is `redis` but container_name is
    # authentik-redis; lookups are by exact container name.
    "redis": "authentik-redis",
    "langfuse": "langfuse",
    "prometheus": "prometheus",
    "grafana": "grafana",
    "authentik": "authentik",
    "caddy": "caddy",
    # Dify has one entry per container, like every app here: a log is one
    # container's. The one-shot init containers of any stack are not listed.
    "dify-web": "dify-web",
    "dify-api": "dify-api",
    "dify-worker": "dify-worker",
    "dify-beat": "dify-beat",
    "dify-plugin-daemon": "dify-plugin-daemon",
    "dify-sandbox": "dify-sandbox",
    "dify-ssrf-proxy": "dify-ssrf-proxy",
    "dify-db": "dify-db",
    "dify-redis": "dify-redis",
    "openhands": "openhands",
    "openhands-overseer": "openhands-overseer",
    "label-studio": "label-studio",
    "jupyterlab": "jupyterlab",
    "unsloth": "unsloth",
    "searxng": "searxng",
    # The OpenAI-compatible HTTP API in front of piper (port 5000).
    "piper-openai": "piper-openai",
    "alertmanager": "alertmanager",
    "dcgm-exporter": "dcgm-exporter",
    "node-exporter": "node-exporter",
    "cadvisor": "cadvisor",
    "authentik-worker": "authentik-worker",
    "authentik-postgres": "authentik-postgres",
    "loadout-manager": "loadout-manager",
}

_DIFY = "one container of Dify; starting or stopping it alone leaves Dify half up"
_MCP_GATEWAY = "mcp-browser and mcp-fetch cannot be reached or load pages without it"
_MONITORING = "monitoring and alerting depend on it"
_SIGN_IN = "part of the sign-in every app is behind"

# Listed for their status and logs only: POST /api/services/<name>/start|stop
# refuse them (409), and GET /api/services gives the reason as log_only_reason.
# Name -> why. Also for Dify: a first start here is `up --no-deps`, which would
# skip its database and init containers.
LOG_ONLY_SERVICES: Dict[str, str] = {
    **{name: _DIFY for name in SERVICE_MAP if name.startswith("dify-")},
    "mcp-relay": _MCP_GATEWAY,
    "mcp-egress": _MCP_GATEWAY,
    "alertmanager": _MONITORING,
    "dcgm-exporter": _MONITORING,
    "node-exporter": _MONITORING,
    "cadvisor": _MONITORING,
    "authentik-worker": _SIGN_IN,
    "authentik-postgres": _SIGN_IN,
    "loadout-manager": "it is the Loadout Manager, which serves this page",
    "openhands-overseer": "it is set up and started on the host with scripts/deploy-phase11.sh",
}

# Opt-in services that GET /api/services lists only once the host has set one up:
# name -> the docker/.env key that does that. Listed when it has a container or the
# key has a value; otherwise the Dashboard, the Tools page and the top bar's counts
# are as if there were no such service (#276, off by default).
OPT_IN_SERVICES: Dict[str, str] = {"openhands-overseer": "OVERSEER_API_TOKEN"}

# The platform the rest depends on: POST /api/services/<name>/stop refuses them
# (409). They can still be started, and restarted on the Operations page. The UI
# offers no toggle for them (ui/src/utils/serviceRegistry.js ALWAYS_ON_SERVICES;
# tests/test_ui_service_names.py keeps the two equal).
SYSTEM_SERVICES = frozenset({
    "authentik", "postgres", "redis", "caddy",   # sign-in, and the way back in
    "open-webui", "prometheus", "grafana",
})

# In SERVICE_MAP but not applied by POST /api/stack/update (and so without a
# rollback): they were listed for status, logs and start/stop, which must not
# change what an update pulls or recreates. authentik-worker is still updated in
# lock step with authentik (api/stack.py LOCKSTEP).
NOT_STACK_UPDATED = frozenset(LOG_ONLY_SERVICES) | {
    "openhands", "label-studio", "jupyterlab", "unsloth", "searxng", "piper-openai",
}

PORT_MAP = {
    "vllm-pair-a": 8000,
    "vllm-pair-b": 8001,
    "vllm-4gpu": 8002,
    "vllm-embed": 8003,
    # bf16 Huihui (loadouts inference-huihui-*-4gpu) sits on 8014/8015 so it can
    # never collide with the FP8 pair, which owns 8004/8005 (FR-16, #130).
    "vllm-huihui": 8014,
    "vllm-huihui-coder": 8015,
    "vllm-huihui-fp8": 8004,
    "vllm-huihui-coder-fp8": 8005,
    "open-webui": 3000,
    "axolotl": None,
    "kohya": 7860,
    "comfyui": 8188,
    "invokeai": 9090,
    "rembg": 8190,
    "whisper-stt": 9099,
    "piper-tts": 5000,
    "n8n": 5678,
    "mcp-filesystem": 3100,
    "mcp-browser": 3101,
    "mcp-code-exec": 3102,
    "mcp-fetch": 3103,
    "mcp-relay": None,     # answers as mcp-browser:3101 and mcp-fetch:3103
    "mcp-egress": None,
    "qdrant": 6333,
    "minio": 9000,
    "postgres": 5432,
    "redis": 6379,
    "langfuse": 3002,
    "prometheus": 9091,   # host port (mapped 9091→9090 inside container)
    "grafana": 3001,       # host port (mapped 3001→3000 inside container)
    "authentik": 9080,     # host port (mapped 9080→9000 inside container)
    "caddy": 80,
    # Host ports; None: not published.
    "dify-web": 3010,
    "dify-api": 5001,
    "dify-worker": None,
    "dify-beat": None,
    "dify-plugin-daemon": None,
    "dify-sandbox": None,
    "dify-ssrf-proxy": None,
    "dify-db": None,
    "dify-redis": None,
    "openhands": 3003,
    "openhands-overseer": 3004,
    "label-studio": 8081,
    "jupyterlab": 8888,
    "unsloth": 8501,       # Unsloth Studio (its JupyterLab is on 8889)
    "searxng": 8080,
    "piper-openai": 5000,
    "alertmanager": 9093,
    "dcgm-exporter": 9400,
    "node-exporter": None,
    "cadvisor": 8989,
    "authentik-worker": None,
    "authentik-postgres": None,
    "loadout-manager": 8800,
}

COMPOSE_FILES = {
    "vllm-pair-a": "compose.inference.yml",
    "vllm-pair-b": "compose.inference.yml",
    "vllm-4gpu":   "compose.inference.yml",
    "vllm-embed":  "compose.inference.yml",
    "vllm-huihui": "compose.inference.yml",
    "vllm-huihui-coder": "compose.inference.yml",
    "vllm-huihui-fp8": "compose.inference.yml",
    "vllm-huihui-coder-fp8": "compose.inference.yml",
    "open-webui":  "compose.webui.yml",
    "axolotl":     "compose.training.yml",
    "kohya":       "compose.training.yml",
    "comfyui":     "compose.studio.yml",
    "invokeai":    "compose.studio.yml",
    "rembg":       "compose.studio.yml",
    "whisper-stt": "compose.inference.yml",
    "piper-tts":   "compose.voice.yml",
    "n8n":         "compose.agentic.yml",
    "mcp-filesystem": "compose.agentic.yml",
    "mcp-browser":    "compose.agentic.yml",
    "mcp-code-exec":  "compose.agentic.yml",
    "mcp-fetch":      "compose.agentic.yml",
    "mcp-relay":      "compose.agentic.yml",
    "mcp-egress":     "compose.agentic.yml",
    "qdrant":      "compose.storage.yml",
    "minio":       "compose.storage.yml",
    "postgres":    "compose.storage.yml",
    "redis":       "compose.auth.yml",
    "langfuse":    "compose.storage.yml",
    "prometheus":  "compose.monitoring.yml",
    "grafana":     "compose.monitoring.yml",
    "authentik":   "compose.auth.yml",
    "caddy":       "compose.caddy.yml",
    "dify-web":           "compose.agentic.yml",
    "dify-api":           "compose.agentic.yml",
    "dify-worker":        "compose.agentic.yml",
    "dify-beat":          "compose.agentic.yml",
    "dify-plugin-daemon": "compose.agentic.yml",
    "dify-sandbox":       "compose.agentic.yml",
    "dify-ssrf-proxy":    "compose.agentic.yml",
    "dify-db":            "compose.agentic.yml",
    "dify-redis":         "compose.agentic.yml",
    "openhands":          "compose.codegen.yml",
    "openhands-overseer": "compose.codegen.yml",
    "label-studio":       "compose.training.yml",
    "jupyterlab":         "compose.training.yml",
    "unsloth":            "compose.training.yml",
    "searxng":            "compose.webui.yml",
    "piper-openai":       "compose.voice.yml",
    "alertmanager":       "compose.monitoring.yml",
    "dcgm-exporter":      "compose.monitoring.yml",
    "node-exporter":      "compose.monitoring.yml",
    "cadvisor":           "compose.monitoring.yml",
    "authentik-worker":   "compose.auth.yml",
    "authentik-postgres": "compose.auth.yml",
    "loadout-manager":    "compose.loadout.yml",
}

# Maps UI service name → actual compose service name when they differ.
# Only needed when the UI name differs from the compose service key.
# Defaults to the SERVICE_MAP value (the container_name, which equals the compose
# service key for everything except Authentik's redis and postgres).
COMPOSE_SERVICE_NAME: dict[str, str] = {"redis": "redis", "authentik-postgres": "postgres"}

# Services that are gated behind a compose profile — must pass --profile when starting
SERVICE_PROFILES = {
    # Every GPU service is behind a compose profile (#123), so a bare
    # `docker compose up -d` starts no GPU service. vllm-embed also belongs to
    # the "4gpu" profile in the compose file.
    "vllm-4gpu":   "4gpu",
    "vllm-embed":  "embed",
    "kohya":       "kohya",
    "whisper-stt": "whisper",
    "comfyui":     "comfyui",
    "vllm-pair-a": "pair-a",
    "vllm-pair-b": "pair-b",
    "vllm-huihui": "huihui",
    "vllm-huihui-coder": "huihui",
    "vllm-huihui-fp8": "huihui-fp8",
    "vllm-huihui-coder-fp8": "huihui-fp8",
    "axolotl":     "training",
    "unsloth":     "training",
    "jupyterlab":  "notebook",
    "invokeai":    "studio",
    "openhands-overseer": "overseer",   # no GPU: opt-in, needs its token
}


# whisper (compose.inference.yml) is pinned to GPU 2 there; the loadouts that
# include it place it on GPU 2 too (profiles.yaml). It uses ~2 GiB of VRAM once
# its model is loaded.
WHISPER_GPU = 2


def _env_gb(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if value <= 0:
        logging.getLogger(__name__).warning("Ignoring invalid %s=%r; using %g", name, raw, default)
        return default
    return value


# Compose service -> GiB of VRAM it holds on each GPU it is assigned in a
# loadout, for services that have no --gpu-memory-utilization (not vLLM). The
# activation gate adds it to what the loadout needs on that GPU. whisper:
# faster-whisper large-v3 at int8_float16 is ~1.6 GiB plus working memory
# (compose.inference.yml); 2 GiB is an estimate, not a measurement. Override
# with WHISPER_VRAM_GB.
FIXED_VRAM_GB: dict[str, float] = {"whisper": _env_gb("WHISPER_VRAM_GB", 2.0)}

# Loadout members that may be down while the rest of the loadout is up: startup
# reconcile still adopts such a stack. whisper: a stack started before #250 has
# no whisper container, and one stopped by hand stays adopted.
OPTIONAL_LOADOUT_SERVICES = frozenset({"whisper"})


GPU_ASSIGNMENT = {
    "vllm-pair-a": [0, 3],
    "vllm-pair-b": [1, 2],
    "vllm-4gpu": [0, 1, 2, 3],
    "vllm-embed": [1],
    "vllm-huihui": [0, 1, 2, 3],
    "vllm-huihui-coder": [0, 1, 2, 3],
    "vllm-huihui-fp8": [1, 2],
    "vllm-huihui-coder-fp8": [0, 3],
    "axolotl": [0, 1, 2, 3],
    "kohya": [1, 2],
    "comfyui": [0],
    "invokeai": [0],
    "jupyterlab": [0],
    "unsloth": [0, 3],
    "whisper-stt": [WHISPER_GPU],
}

# Secrets the platform generates and owns. scripts/init-secrets.sh is the
# reference generator; keep the two in step. Everything else in docker/.env
# (GHCR_TOKEN, HUGGINGFACE_TOKEN, WANDB_API_KEY, ...) is a credential the user
# brings and is never generated or rotated by the API. N8N_ENCRYPTION_KEY is
# deliberately absent: n8n generates and persists its own, and injecting one
# later breaks every stored credential.
#
#   db_roles  (container, admin user, database, role) whose password IS the
#             value. Postgres reads POSTGRES_PASSWORD only on first init, so
#             rotation runs ALTER ROLE there before docker/.env is touched.
#   recreate  (compose file, service) that read the value from the environment.
#             They are recreated, not restarted: `restart` does not re-read .env.
#   rotate    None when rotatable; otherwise why it must not be rotated here.
# See docs/runbooks/rotate-postgres-passwords.md.
MANAGED_SECRETS = {
    "POSTGRES_ADMIN_PASSWORD": {
        "db_roles": [("postgres", "admin", "postgres", "admin")],
        "recreate": [], "rotate": None},
    "LANGFUSE_DB_PASSWORD": {
        "db_roles": [("postgres", "admin", "postgres", "langfuse")],
        "recreate": [("compose.storage.yml", "langfuse")], "rotate": None},
    "N8N_DB_PASSWORD": {
        # n8n runs on SQLite; only the unused shared-postgres role holds it.
        "db_roles": [("postgres", "admin", "postgres", "n8n")],
        "recreate": [], "rotate": None},
    "DIFY_DB_PASSWORD": {
        # Same value is the shared-postgres `dify` role AND the dify-db superuser.
        "db_roles": [("postgres", "admin", "postgres", "dify"),
                     ("dify-db", "dify", "dify", "dify")],
        # Every Dify service that connects to dify-db with it (the plugin daemon has its
        # own database, dify_plugin, on the same server and role).
        "recreate": [("compose.agentic.yml", "dify-api"),
                     ("compose.agentic.yml", "dify-worker"),
                     ("compose.agentic.yml", "dify-beat"),
                     ("compose.agentic.yml", "dify-plugin-daemon")], "rotate": None},
    "AUTHENTIK_PG_PASSWORD": {
        "db_roles": [("authentik-postgres", "authentik", "authentik", "authentik")],
        "recreate": [("compose.auth.yml", "authentik"),
                     ("compose.auth.yml", "authentik-worker")], "rotate": None},
    "AUTHENTIK_REDIS_PASSWORD": {
        "db_roles": [],
        "recreate": [("compose.auth.yml", "redis"),
                     ("compose.auth.yml", "authentik"),
                     ("compose.auth.yml", "authentik-worker")], "rotate": None},
    "MINIO_ROOT_PASSWORD": {
        "db_roles": [], "recreate": [("compose.storage.yml", "minio")], "rotate": None},
    "LANGFUSE_NEXTAUTH_SECRET": {
        "db_roles": [], "recreate": [("compose.storage.yml", "langfuse")], "rotate": None},
    "LANGFUSE_SALT": {
        # Langfuse's SALT (#197): the fast hash of every API secret key is made with it.
        # A new value would not break the keys (each is re-checked against its
        # bcrypt hash once and re-hashed), but there is no reason to rotate it, so the
        # API leaves it alone like the other keys the installed data was made with.
        "db_roles": [], "recreate": [("compose.storage.yml", "langfuse")],
        "rotate": "Langfuse hashes API keys with this salt; keep the value it was set up with. "
                  "Edit docker/.env by hand if you really must (existing keys are re-hashed on next use)."},
    "WEBUI_SECRET_KEY": {
        "db_roles": [], "recreate": [("compose.webui.yml", "open-webui")], "rotate": None},
    "WEBUI_ADMIN_PASSWORD": {
        # Initial password of the admin Open WebUI creates at start while it has no users
        # (#245). Ignored once any user exists, so rotating it would only make docker/.env
        # disagree with the real password.
        "db_roles": [], "recreate": [],
        "rotate": "Open WebUI uses this only to create the first admin; change the password "
                  "in Open WebUI (Settings > Account) instead."},
    "MCP_AUTH_TOKEN": {
        # Shared MCP bearer token (#138, #164): the fallback for a server with no
        # token of its own and, until MCP_ACCEPT_LEGACY_TOKEN=0, accepted by all
        # four (#215), so rotating it recreates all of them. loadout-manager
        # reads the MCP tokens from the mounted docker/.env on every probe, so it is not a
        # consumer here (recreating the container that runs this API would
        # also kill the rotation request). Clients configured by hand, such as
        # an Open WebUI External Tools connection, must be updated by hand.
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "mcp-fetch"),
                     ("compose.agentic.yml", "mcp-code-exec"),
                     ("compose.agentic.yml", "mcp-filesystem"),
                     ("compose.agentic.yml", "mcp-browser"),
                     ("compose.webui.yml", "open-webui")], "rotate": None},
    # One token per MCP server (#215): only that server and Open WebUI's pipe hold it.
    "MCP_FILESYSTEM_TOKEN": {
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "mcp-filesystem"),
                     ("compose.webui.yml", "open-webui")], "rotate": None},
    "MCP_BROWSER_TOKEN": {
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "mcp-browser"),
                     ("compose.webui.yml", "open-webui")], "rotate": None},
    "MCP_CODE_EXEC_TOKEN": {
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "mcp-code-exec"),
                     ("compose.webui.yml", "open-webui")], "rotate": None},
    "MCP_FETCH_TOKEN": {
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "mcp-fetch"),
                     ("compose.webui.yml", "open-webui")], "rotate": None},
    "AUTHENTIK_SECRET_KEY": {
        "db_roles": [], "recreate": [],
        "rotate": "Authentik must keep the secret key it was installed with."},
    "DIFY_SECRET_KEY": {
        "db_roles": [], "recreate": [],
        "rotate": "Dify encrypts stored credentials with this key; changing it loses them."},
    # Shared secrets between the Dify services (#244). Nothing is encrypted with them, so
    # they rotate freely; every service holding the value is recreated together.
    "DIFY_INNER_API_KEY": {
        # dify-api accepts the plugin daemon's calls back into the API with it
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "dify-api"),
                     ("compose.agentic.yml", "dify-worker"),
                     ("compose.agentic.yml", "dify-plugin-daemon")], "rotate": None},
    "DIFY_PLUGIN_DAEMON_KEY": {
        # dify-api -> plugin daemon
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "dify-api"),
                     ("compose.agentic.yml", "dify-worker"),
                     ("compose.agentic.yml", "dify-plugin-daemon")], "rotate": None},
    "DIFY_SANDBOX_API_KEY": {
        # dify-api -> code sandbox
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "dify-api"),
                     ("compose.agentic.yml", "dify-worker"),
                     ("compose.agentic.yml", "dify-sandbox")], "rotate": None},
    "DIFY_REDIS_PASSWORD": {
        # dify-redis (#290) and every service that talks to it
        "db_roles": [],
        "recreate": [("compose.agentic.yml", "dify-redis"),
                     ("compose.agentic.yml", "dify-api"),
                     ("compose.agentic.yml", "dify-worker"),
                     ("compose.agentic.yml", "dify-beat"),
                     ("compose.agentic.yml", "dify-plugin-daemon")], "rotate": None},
    "DIFY_INIT_PASSWORD": {
        # Dify asks for it (/init) before its first-admin setup (#329). Once an admin
        # exists Dify never asks again, and a rotated value would be token_urlsafe(32),
        # longer than the 30 characters Dify accepts, so it is not rotated.
        "db_roles": [], "recreate": [],
        "rotate": "Dify only asks for this before its first admin exists; to change it, "
                  "edit docker/.env (at most 30 characters) and recreate dify-api."},
    "ALERTMANAGER_WEBHOOK_TOKEN": {
        # Bearer secret Alertmanager presents to POST /api/alerts/webhook. The
        # loadout-manager reads docker/.env per request, so only Alertmanager (which
        # writes it to a file at start) needs recreating.
        "db_roles": [], "recreate": [("compose.monitoring.yml", "alertmanager")],
        "rotate": None},
    "GF_ADMIN_PASSWORD": {
        "db_roles": [], "recreate": [],
        "rotate": "Grafana applies this only on first start; change the password in "
                  "Grafana (grafana cli admin reset-admin-password) instead."},
}

# Generated once by the setup wizard alongside MANAGED_SECRETS. These two are
# user-editable afterwards via the Settings page (CONFIG_SCHEMA), not rotated.
GENERATED_SECRETS = list(MANAGED_SECRETS) + [
    "JUPYTER_TOKEN", "LABEL_STUDIO_PASSWORD",
    "UNSLOTH_STUDIO_PASSWORD", "UNSLOTH_JUPYTER_PASSWORD",
]

# Generated secrets that must be shorter than the default token_urlsafe(32) (43
# characters): key -> bytes for secrets.token_hex (2 characters per byte). Dify
# accepts an INIT_PASSWORD of at most 30 characters; a longer one can never be typed.
SECRET_HEX_BYTES = {"DIFY_INIT_PASSWORD": 15}

# Generated like the rest, but a host without them is still complete: each MCP
# server falls back to MCP_AUTH_TOKEN (#215), so a host set up earlier must not
# be sent back to the setup wizard for lacking them.
OPTIONAL_SECRETS = frozenset({
    "MCP_FILESYSTEM_TOKEN", "MCP_BROWSER_TOKEN", "MCP_CODE_EXEC_TOKEN", "MCP_FETCH_TOKEN",
    # Unset, Dify's first-admin setup is only behind Authentik, as before #329.
    "DIFY_INIT_PASSWORD",
    # Only the optional Unsloth container uses these (profile "training", #137).
    "UNSLOTH_STUDIO_PASSWORD", "UNSLOTH_JUPYTER_PASSWORD",
})

# Secrets that must be non-empty in docker/.env before a service can start.
SECRETS_REQUIRED = {
    "langfuse": ["LANGFUSE_DB_PASSWORD", "LANGFUSE_NEXTAUTH_SECRET", "LANGFUSE_SALT"],
    "postgres": ["POSTGRES_ADMIN_PASSWORD"],
    # Both containers refuse to start without these (compose.training.yml, #290).
    "label-studio": ["LABEL_STUDIO_PASSWORD"],
    "jupyterlab":   ["JUPYTER_TOKEN"],
    "minio":    ["MINIO_ROOT_PASSWORD"],
    "grafana":  ["GF_ADMIN_PASSWORD"],
    # ghcr.io/bmaltais/kohya-ss is a public package — no GHCR auth needed.
    "authentik": ["AUTHENTIK_SECRET_KEY", "AUTHENTIK_REDIS_PASSWORD", "AUTHENTIK_PG_PASSWORD"],
    # Authentik's cache (compose.auth.yml passes it to --requirepass).
    "redis":    ["AUTHENTIK_REDIS_PASSWORD"],
    # Authentik (SSO) secrets required by caddy forward-auth.
    "caddy":    ["AUTHENTIK_SECRET_KEY"],
}

# Batch (run-to-completion) services: the container exits when its job is done.
# The post-start liveness check is skipped, and a stopped one is not recreated
# after a setting changes, so that the log of its last run is kept.
# Not unsloth: it is `restart: no` too, but it serves Studio until stopped.
BATCH_SERVICES = {"axolotl"}

# Host directories that must exist before the service can start.
REQUIRED_HOST_DIRS = {
    "comfyui":    ["/data/outputs/comfyui", "/data/models/comfyui/checkpoints"],
    "invokeai":   ["/data/outputs/invokeai", "/data/models/invokeai"],
    "rembg":      ["/data/outputs/rembg"],
    "whisper-stt": ["/data/models/whisper", "/data/audio"],
    "piper-tts":  ["/data/models/piper", "/data/audio"],
    "kohya":      ["/data/datasets/images", "/data/models/comfyui/loras",
                   "/data/checkpoints/kohya", "/data/models/comfyui/checkpoints"],
    "axolotl":    ["/data/datasets/text", "/data/checkpoints/axolotl", "/data/models/vllm"],
    "unsloth":    ["/data/datasets/text", "/data/checkpoints/unsloth", "/data/models/vllm",
                   "/data/unsloth/workspace", "/data/unsloth/studio"],
}

# External services, as seen from inside the loadout-manager container.
# "localhost" there is the container itself, so services on the shared
# ai-workstation network are reached by container name and container-internal
# port (not the host-published port). Each can be overridden with an
# environment variable of the same name.
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus:9090")
LANGFUSE_URL = os.getenv("LOADOUT_LANGFUSE_URL", "http://langfuse:3000")
MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "minio:9000")   # host:port, no scheme
QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant:6333")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
# vLLM servers, by container name. Every vLLM container listens on 8000 inside
# the network; the 8000-8003 numbers in PORT_MAP are host-published ports.
VLLM_PAIR_A_URL = os.getenv("VLLM_PAIR_A_URL", "http://vllm-pair-a:8000")
VLLM_PAIR_B_URL = os.getenv("VLLM_PAIR_B_URL", "http://vllm-pair-b:8000")
VLLM_4GPU_URL = os.getenv("VLLM_4GPU_URL", "http://vllm-4gpu:8000")
VLLM_EMBED_URL = os.getenv("VLLM_EMBED_URL", "http://vllm-embed:8000")
VLLM_HUIHUI_URL = os.getenv("VLLM_HUIHUI_URL", "http://vllm-huihui:8000")
VLLM_HUIHUI_CODER_URL = os.getenv("VLLM_HUIHUI_CODER_URL", "http://vllm-huihui-coder:8000")
VLLM_HUIHUI_FP8_URL = os.getenv("VLLM_HUIHUI_FP8_URL", "http://vllm-huihui-fp8:8000")
VLLM_HUIHUI_CODER_FP8_URL = os.getenv("VLLM_HUIHUI_CODER_FP8_URL", "http://vllm-huihui-coder-fp8:8000")
VLLM_URLS = {
    "vllm-pair-a": VLLM_PAIR_A_URL,
    "vllm-pair-b": VLLM_PAIR_B_URL,
    "vllm-4gpu": VLLM_4GPU_URL,
    "vllm-embed": VLLM_EMBED_URL,
    "vllm-huihui": VLLM_HUIHUI_URL,
    "vllm-huihui-coder": VLLM_HUIHUI_CODER_URL,
    "vllm-huihui-fp8": VLLM_HUIHUI_FP8_URL,
    "vllm-huihui-coder-fp8": VLLM_HUIHUI_CODER_FP8_URL,
}
# Authentik is on its own ai-auth network, so it is reached through its
# published port on the host (compose maps host.docker.internal to the host).
AUTHENTIK_URL = os.getenv("AUTHENTIK_URL", "http://host.docker.internal:9080")

# User-configurable settings exposed in the Settings UI.
# Tuple: (category, key, description, sensitive, affects)
# sensitive=True → value is masked in API responses; never returned in plaintext.
# affects → list of service names to restart after an update.
CONFIG_SCHEMA = [
    ("Registry Access", "GHCR_USER",            "GitHub Container Registry username",                    False, []),
    ("Registry Access", "GHCR_TOKEN",           "GitHub Container Registry PAT (scope: read:packages)",  True,  []),
    ("AI Providers",    "HUGGINGFACE_TOKEN",     "HuggingFace API token for downloading gated models",   True,  ["axolotl", "unsloth"]),
    ("AI Providers",    "WANDB_API_KEY",         "Weights & Biases API key for training run logging",    True,  ["axolotl", "unsloth"]),
    ("Training",        "LABEL_STUDIO_PASSWORD", "Label Studio admin password",                           True,  ["label-studio"]),
    ("Training",        "JUPYTER_TOKEN",         "JupyterLab access token",                               True,  ["jupyterlab"]),
    ("Training",        "UNSLOTH_STUDIO_PASSWORD", "Unsloth Studio login password",                       True,  ["unsloth"]),
    ("Training",        "UNSLOTH_JUPYTER_PASSWORD", "Unsloth JupyterLab password",                        True,  ["unsloth"]),
    ("Training",        "AXOLOTL_CONFIG",        "Axolotl training config filename (e.g. qlora_4gpu.yml)", False, []),
    ("Access",          "AUTHENTIK_TOKEN",       "Authentik API token (Directory > Tokens, intent API) for user and group management", True, []),
    ("Access",          "LANGFUSE_PUBLIC_KEY",   "Langfuse project public key (Langfuse UI > project settings > API Keys) for the LLM Traces panel; applies immediately, no restart", True, []),
    ("Access",          "LANGFUSE_SECRET_KEY",   "Langfuse project secret key (same place; shown once) for the LLM Traces panel; applies immediately, no restart", True, []),
    ("System",          "KOVATI_OS_MODE",        "System mode: workstation or appliance. Appliance turns on API authentication like LOADOUT_REQUIRE_AUTH=true and applies immediately, no restart; create an API key or sign in through Authentik first (docs/security-api-access.md)", False, []),
    ("System",          "LOADOUT_REQUIRE_AUTH",  "Require an API key or Authentik sign-in for the Loadout API (true/false). Everything except health, status, telemetry reads and the UI files is protected. Create a key first (docs/security-api-access.md)", False, []),
    ("System",          "LOADOUT_TRUSTED_PROXIES", "Comma-separated CIDRs whose X-Authentik-Username / X-Authentik-Groups headers are trusted. Default: Caddy's fixed address on ai-loadout only (CADDY_LOADOUT_IP, 172.29.250.254/32)", False, []),
    ("System",          "LOADOUT_ADMIN_GROUP",   "Authentik group allowed to use /api/admin, /api/secrets, /api/keys, /api/config and delete storage files (default 'authentik Admins'); API keys with scope admin (or no scope) count as admin, other scopes are read-only", False, []),
    ("System",          "LOADOUT_ALLOWED_HOSTS", "Extra Host names the Loadout API answers to, comma-separated (e.g. box.tailnet.ts.net or *.corp.example). IP addresses, localhost, ai.local, *.local, WORKSTATION_HOST and names without a dot are always allowed; anything else gets 400 (DNS-rebinding defence)", False, []),
    ("System",          "LOADOUT_ALLOWED_ORIGINS", "Extra browser origins allowed to make writes, comma-separated (e.g. http://localhost:5173). WORKSTATION_HOST, ai.local and localhost are always allowed. The CORS response policy is built at startup, so restart loadout-manager after changing this or WORKSTATION_HOST", False, []),
]

CONFIG_SCHEMA_MAP = {
    key: {"category": cat, "description": desc, "sensitive": sensitive, "affects": affects}
    for cat, key, desc, sensitive, affects in CONFIG_SCHEMA
}

# Training engines
class TrainingEngine(str, Enum):
    AXOLOTL = "axolotl"
    KOHYA = "kohya"
    UNSLOTH = "unsloth"

class LogLevel(str, Enum):
    DEBUG = "debug"
    INFO = "info"
    WARN = "warn"
    ERROR = "error"
