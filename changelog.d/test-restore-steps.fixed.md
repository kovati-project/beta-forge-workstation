- The restore steps in the backup's `MANIFEST.txt` are corrected and tested: a host directory
  archive (`project-configs`, `lora-adapters`, `vllm-models`) is extracted into the parent
  directory, as the archive holds the directory itself, with `tar -p` so the restoring
  shell's umask does not change the modes; `recent-checkpoints` is extracted at `/` over the
  current checkpoints, which stay in place, as it holds only the files changed in the 7 days
  before the backup; `docker-env` has commands that first save the current `.env` (mode 600),
  then replace its content (`cp`, `chmod 600`, and `chown` to the owner of `docker/`);
  bind-mounted directories use `DATA_ROOT`, quoted; the dump section says to restore a
  database from its dump or its data directory, not both, checks that the dump is complete,
  and names container and user for each dump and which errors to expect; and the steps say
  to work from a root shell, check an archive with `tar tzf` first, and move the current data
  aside (never remove it) to restore into an empty volume or directory.
  `scripts/tests/test-backup-restore-kinds.sh` (CI job `backup-restore-cycle`) restores the
  host directories, checkpoints, `docker-env`, bind-mounted directories, volume copies and a
  PostgreSQL dump with these steps and compares the result (moving minio's excluded buckets
  back is not tested).
