- `deploy-phase02.sh --post-reboot` no longer restarts Docker, and so stops every running
  container, when nothing changed. It restarts only when `daemon.json` was written since Docker
  started (by the script, by hand, or by a run that was interrupted), when Docker is not running
  or when it has no nvidia runtime, and says so first.
- `predeploy-check.sh` no longer tells you to remove another app's container because its service is
  also called `postgres` or `redis`. A container of another compose project counts as ours only
  under a name our compose files create, and when it takes such a name the check says to look
  whose it is before removing it.
- `predeploy-check.sh --env-file` without a file is a usage error (exit 2), not an "unbound
  variable" crash.
