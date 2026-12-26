- `sync-checkpoints.sh` no longer lets the MinIO copies pile up: each new copy is
  checked against the local files (names and sizes) and marked, and after a run
  whose uploads all passed, folders older than the newest 3 marked copies of each
  source are deleted. Copies made before this change are deleted too once 3 newer
  marked ones exist. Set `SYNC_CHECKPOINTS_KEEP` in `docker/.env` or pass `--keep N`
  (0 deletes nothing); `--dry-run` shows what a run would upload and delete.
