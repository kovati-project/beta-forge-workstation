- `scripts/predeploy-check.sh` now fails when Docker is older than 28, or does not tell its version,
  while `mcp-fetch` or `mcp-browser` is in use. Both need Docker 28; until now only
  `deploy-phase08.sh` checked it.
