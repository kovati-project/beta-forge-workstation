- With a Docker older than 28, `scripts/update.sh` now stops before it pulls or changes anything
  while `mcp-fetch` or `mcp-browser` has a container (unless it is in `DISABLED_SERVICES` and not
  running), as applying them would fail halfway through the update. Upgrade Docker, or put both
  in `DISABLED_SERVICES` and stop them. It does the same when Docker does not tell its version.
