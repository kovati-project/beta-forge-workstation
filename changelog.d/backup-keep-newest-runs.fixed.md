- `scripts/backup.sh` never prunes the newest 7 full backups, here or in MinIO. Runs were
  removed by age alone, so the first good run after more than 30 days without one, or after
  the clock had jumped ahead, deleted every older backup. When the script cannot
  read an older run, on disk or in MinIO, it prunes nothing there and says so.
