- Recreating the MinIO container drops the `mc` alias, and `scripts/backup.sh` then skipped the
  MinIO copy and still exited 0. It now saves the alias again, from the keys inside the container.
  Where the `minio` container exists (running or not), a copy that cannot be made marks the run
  FAILED (`minio-sync`, exit 1); a host that never created it lists the copy as `SKIPPED`.
- A backup stopped during an upload to MinIO no longer leaves a cut-off object there, and no
  longer removes a datasets archive that had already been uploaded completely. A run killed
  outright while it copies to MinIO reads as incomplete, not as a success.
- A failed MinIO copy (a failed upload too) no longer stops old local runs from being pruned: the
  run still exits 1, and the copies in MinIO are pruned only after a complete copy. A missing
  `backups` bucket is named in the log, with `scripts/setup-minio-buckets.sh`.
