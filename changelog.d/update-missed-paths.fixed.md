- `update.sh` no longer records changes as applied when it did nothing with them. It now
  rebuilds the Loadout Manager when only its packages (`Dockerfile`,
  `requirements.txt`), `VERSION` or `compose.loadout.yml` change, rebuilds the MCP server
  images when their sources change, and restarts `piper-openai`, `openhands` or
  `dify-ssrf-proxy` when the file mounted into it changes. A change that only affects GPU
  services (`nccl.conf`) is reported like other GPU changes.
- `update.sh` now says what to run when a file changes that is in use as a copy: the
  Caddyfile, the systemd unit, the SearXNG and `init.sql` templates and the Open WebUI
  pipe. It does not apply these itself.
- Changes to tests, docs and dev requirements no longer rebuild the Loadout Manager.
