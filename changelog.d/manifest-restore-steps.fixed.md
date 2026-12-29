- The restore steps that `scripts/backup.sh` writes into `MANIFEST.txt` no longer unpack an
  archive over the data of a Docker volume in use. They now stop the containers, copy the volume
  aside, check the archive, and replace the volume. The compose commands there name the repo, so
  they no longer fail in the backup directory. Runs made before this keep the old steps: use
  "Docker Volume Corruption" in `docs/troubleshooting-runbook.md` for those.
