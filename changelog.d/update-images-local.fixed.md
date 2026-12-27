- `scripts/update-system.sh images` no longer reports "Pull failed" for the stacks with images that are
  built on the workstation (MinIO and the MCP servers). It leaves those out, as `check` already did;
  `scripts/update.sh` builds them.
