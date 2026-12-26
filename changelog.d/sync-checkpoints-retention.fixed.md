- `sync-checkpoints.sh` can now stop the MinIO copies piling up. Retention is off
  by default. With `SYNC_CHECKPOINTS_KEEP=N` in `docker/.env` or `--keep N`, each
  new copy is checked against the local files (names and sizes) and marked, and
  after a run whose uploads all passed, folders older than the newest N marked
  copies of each source are deleted. With it on, a file deleted locally is
  eventually deleted in MinIO too, once N newer copies exist. Copies without a
  mark (made before this change, or interrupted) are left alone unless
  `--prune-unmarked` is given. `--dry-run` shows what a run would upload and
  delete, `--prune-only` prunes without uploading (for a full MinIO). New copies
  are named by UTC time.
