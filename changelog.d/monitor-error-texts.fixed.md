- Monitor: the container table, the history graphs and the LLM traces name the same fault in
  the same words: unreachable, timed out, busy, may still be starting, or a wrong address.
  They no longer show the name of a Python error, and a Langfuse that hangs is no longer
  called unreachable.
- `GET /api/traces` answers 503 with the reason when Langfuse returns another HTTP status.
  It was a 502, and the page showed two status codes in one line.
- `GET /api/metrics/containers` and `GET /api/traces` limit the time for a whole answer from
  Prometheus (5 seconds) or Langfuse (25 seconds for each page); a slow trickle had no limit.
- `GET /api/metrics/containers`: all clients share one reading, reused for 5 seconds.
