- `validate-phase09.sh` checks PostgreSQL inside its container, so it no longer fails on a
  host without the PostgreSQL client, and Qdrant at `/healthz`, the address it has. A failing
  Qdrant health check is now a failure, not a warning.
- `validate-phase10.sh` checks the Prometheus configuration with `promtool` in the running
  container. Before, `promtool` never ran, and a broken configuration gave only a warning. An
  invalid one now fails the phase, with the reason.
- The manual steps printed by `validate-phase07.sh` and `validate-phase09.sh` name the right
  place for the JupyterLab token and commands that work on the host, and `validate-phase08.sh`
  no longer calls a stopped `mcp-code-exec` disabled.
