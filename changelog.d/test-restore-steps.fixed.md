- The restore steps in the backup's `MANIFEST.txt` are corrected and tested: a host directory
  archive (`project-configs`, `lora-adapters`, `vllm-models`) is extracted into the parent
  directory, as the archive holds the directory itself, with `tar -p` so the restoring
  shell's umask does not change the modes; `recent-checkpoints` is extracted at `/`;
  `docker-env` has a command (`cp` into place, then `chmod 600`); bind-mounted directories
  use `DATA_ROOT`; the dump section names container and user for each dump and which errors
  to expect; and the steps say to restore into an empty volume or directory.
  `scripts/tests/test-backup-restore-kinds.sh` (CI job `backup-restore-cycle`) restores every
  archive kind with these steps and compares the result.
