- **A data disk that is missing or mounted late is noticed**, once you mark it with
  `bash scripts/mark-data-disk.sh`. When `/data` then does not hold the marker (not
  mounted, or another disk), `start-all.sh` starts no stack, `backup.sh` makes no
  backup and removes no old one, and `healthcheck.sh` fails. Before, containers
  started on empty folders and the backup saved them as a good run. Without a marker
  nothing changes; where `/data` has a disk of its own, these scripts say in one line
  how to set one. `setup-storage.sh` marks a new, empty disk mounted at `/data` by
  itself.
- The nightly backup service waits for `/data` to be mounted
  (`RequiresMountsFor=/data`), after `install-backup-timer.sh` has run again.
