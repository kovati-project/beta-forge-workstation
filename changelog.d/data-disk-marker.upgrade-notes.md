- **If `/data` is a disk of its own, do this once after the update:** check with
  `findmnt /data` that it is mounted, run `bash scripts/mark-data-disk.sh`, then
  `sudo bash scripts/install-backup-timer.sh` so that the backup service waits for
  the disk. Containers that Docker starts by itself at boot still do not wait; see
  "The Data Disk Marker" in `docs/troubleshooting-runbook.md` for that.
