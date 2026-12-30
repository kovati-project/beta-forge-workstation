- `reset-secrets.sh` no longer goes on to delete `docker/.env` and the other secrets after
  Ctrl-C, or when Docker can't be reached or stops no stack. A run that ends before the
  deletion says so, names the stacks it had stopped and how to start them again. If
  `docker/.env` can't be copied (a full disk), the half copy is removed and nothing is
  deleted. A stack that is not down after 10 minutes (`RESET_STOP_TIMEOUT`) ends the run.
