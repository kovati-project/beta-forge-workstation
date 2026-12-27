- `scripts/predeploy-check.sh` now fails when Docker is older than 28, or does not tell its version,
  unless `mcp-fetch` and `mcp-browser` are both in `DISABLED_SERVICES` and neither is running. Both
  need Docker 28; until now only `deploy-phase08.sh` checked it.
