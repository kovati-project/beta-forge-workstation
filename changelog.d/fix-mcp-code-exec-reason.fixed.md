- mcp-code-exec: a run ended by a limit says which one. The result has
  `stopped_by` ("time", "cpu", "memory" or "file_size") and `reason`, a sentence
  that says so, and `cpu_seconds` is the CPU time the run used. Before, a run
  stopped by the CPU or the memory limit only had `exit_code: -9`. An exit code
  the snippet chose is never put down to a limit. At its CPU limit a run now
  gets SIGXCPU (`exit_code: -24`), and SIGKILL one second later only if it
  catches that.
- mcp-code-exec: a call whose client has gone (it cancelled the call, or its
  connection closed) no longer keeps its place in the queue: a waiting run is
  dropped, and a running one is stopped and cleaned up at once. Before, every
  abandoned run still ran to its end, and the next caller waited for all of them.
- mcp-code-exec: a call that has to wait for other runs sends a progress
  notification ("Queued: N run(s) ahead"), if the client asked for progress, and
  its result has `queued_seconds`.
- mcp-code-exec: the image has to be rebuilt for these: its tag is now
  `mcp-code-exec:10`, so `up` builds it.
