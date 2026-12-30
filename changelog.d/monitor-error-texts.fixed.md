- Monitor: the container table, the history graphs and the LLM traces name the same fault in
  the same words: timed out, unreachable, busy, may still be starting, or a wrong address.
  The container table no longer shows the name of a Python error, and a Langfuse that hangs
  is no longer called unreachable.
- `GET /api/traces` answers 503 with the reason when Langfuse returns another HTTP status.
  It was a 502, and the page showed two status codes in one line.
- `GET /api/metrics/containers` and `GET /api/traces` limit the time for a whole answer from
  Prometheus (5 seconds) or Langfuse (10 seconds for each page); a slow trickle had no limit.
- `GET /api/metrics/containers`: all clients share one reading, at most 5 seconds old.
