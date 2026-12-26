- The phase 09, 10 and 12 deploy scripts, the phase 09 and 12 validate scripts,
  `setup-systemd-service.sh`, `sync-checkpoints.sh` and `update-system.sh` now run
  with `set -u`: a variable that does not exist stops the script instead of being
  read as empty. A `PHASE09_TIMEOUT`, `PHASE10_TIMEOUT` or `PHASE12_TIMEOUT` that
  is not a whole number of seconds (or has more than six digits) is warned about and the default is used (a word
  there used to mean "do not wait").
  The same goes for `LOADOUT_STOP_WAIT`.
