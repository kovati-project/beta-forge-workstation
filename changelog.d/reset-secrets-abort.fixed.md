- `reset-secrets.sh` no longer goes on to delete `docker/.env` and the other secrets after
  Ctrl-C, or when Docker can't be reached or stops no stack. A run that ends before the
  deletion says so, names the stacks it had stopped and how to start them again. If
  `docker/.env` can't be copied (a full disk), the half copy is removed and nothing is
  deleted. A stack that is not down after 10 minutes (`RESET_STOP_TIMEOUT`) ends the run.
- When `reset-secrets.sh` can stop no stack, for example because Compose can't read
  `docker/.env`, it says how to move the file aside and run it again. It deletes nothing
  when `docker/.env` is a link, or when a container of a stack it stopped is still running.
