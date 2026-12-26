- `BACKUP_INCLUDE_DATASETS=true` in `docker/.env` makes `scripts/backup.sh` (mode `all`) also
  archive `/data/datasets`, and the new mode `datasets` archives it alone. It is off by default;
  while it is off, the run's `MANIFEST.txt` and the backup API list the datasets as skipped,
  with how to turn them on.
