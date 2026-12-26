- `scripts/reset-secrets.sh` no longer says that `configs/postgres/init.sql` or
  `configs/searxng/settings.yml` was removed when that failed. It names the files that
  are left, how to delete them, and exits 1. It also deletes copies that an interrupted
  SearXNG render left behind.
- `scripts/convert-fp8-block.sh --check` also runs when the disk is full: it writes
  nothing.
