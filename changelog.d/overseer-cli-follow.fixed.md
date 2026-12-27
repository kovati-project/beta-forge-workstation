- `scripts/overseer.py`: `--follow` prints the task once, not every 10 s, and keeps
  trying through a lost connection for up to 5 minutes. A dropped connection, a
  timeout or an answer that is not JSON ends a command with one line instead of a
  traceback, Ctrl-C ends quietly, and `list` shows the creation date.
- OpenHands overseer: `next` for a run that ends while it waits now shows the result. Before, it
  failed on an answer that still said `running`.
