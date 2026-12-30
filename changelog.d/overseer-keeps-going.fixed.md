- OpenHands overseer: a database that cannot be written for a while (full disk, locked,
  read-only) no longer leaves the running task stuck and the queue dead without a sign. The
  overseer waits and goes on once it can, without sending, starting or reviewing anything a
  second time; an operator's stop and the runtime limit still stop the agent meanwhile.
  `/health` and `healthcheck.sh` name the problem, and API calls that need the database answer
  503.
- OpenHands overseer: an answer from OpenHands that cannot be used (a web page, cut-off or
  empty JSON, the wrong shape) no longer fails the task at once. It gets the same tries as a
  server error, and the reason names it. An events page that does not move on is no longer
  asked for without end.
- OpenHands overseer: the reason recorded for a failed task is never empty or a bare word;
  it names the kind of error.
