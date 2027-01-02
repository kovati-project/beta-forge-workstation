- `start-all.sh` (and so the start at boot) now stops on an incomplete settings file. When
  `docker/.env` has no value for a database password, or Authentik's secret key, of a stack that
  is already on the machine, no stack is started and nothing is written. The message names the
  missing settings and how to put the file back
  (`docs/troubleshooting-runbook.md`, "start-all.sh says docker/.env is incomplete").
