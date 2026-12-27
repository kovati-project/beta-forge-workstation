- With a Docker older than 28, `scripts/update.sh` now stops before it pulls or changes anything
  while `mcp-fetch` or `mcp-browser` has a container (unless it is in `DISABLED_SERVICES` and not
  running), or an unfinished update is to start it again. It cannot know beforehand whether the
  update would have to apply them, which such a Docker cannot do. Upgrade Docker, or put both in
  `DISABLED_SERVICES` and stop them. It does the same when Docker does not tell its version.
