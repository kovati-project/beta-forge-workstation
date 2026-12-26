- A numeric setting that is not a number, or is out of range, no longer stops
  loadout-manager or mcp-code-exec: `VOICE_MAX_UPLOAD_MB`, `ALERT_FIRING_STALE_HOURS`,
  `KOVATI_SETUP_PULL_TIMEOUT`, `LOADOUT_GPU_SLOTS`, `LOADOUT_GPU_COUNT`,
  `LOADOUT_GPU_VRAM_GB`, `POSTGRES_PORT`, `LLM_PROXY_PORT`, `MCP_PORT`,
  `CODE_EXEC_MAX_TIMEOUT` (1 to 3600) and `CODE_EXEC_MAX_OUTPUT_BYTES` (1 to
  16 MiB) log a warning and use the default (image `mcp-code-exec:7`).
- `PIPER_VOICE` in `docker/.env` now also reaches loadout-manager, which kept
  `en_US-lessac-high` whatever Piper and Open WebUI were given.
