- With `BACKUP_INCLUDE_DATASETS=true`, `scripts/backup.sh` now archives the datasets after the
  other archives, the manifest, the MinIO sync and the pruning of old runs, so a slow datasets
  archive that runs into the timer's timeout no longer costs the night's manifest and MinIO copies.
- A failed datasets step (or an unusable `BACKUP_INCLUDE_DATASETS` value) no longer stops old runs
  from being pruned, which left a full disk full; the run still exits 1, and no partial
  `datasets.tar.gz` is left behind.
