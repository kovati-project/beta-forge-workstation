- Real errors that had no level now show under the ERROR filter of the log
  viewer and on the Operations page: JSON logs such as Caddy's and Authentik's
  (`"level":"error"`), Python tracebacks and exceptions (`RuntimeError: ...`,
  `torch.cuda.OutOfMemoryError: ...`), Go and Rust crashes (`panic:`,
  `panicked at`), Postgres `PANIC:`, and the error lines of nginx, cAdvisor and
  Jupyter. Redis warnings show under WARN. A JSON log line takes the usual
  level it states (debug to fatal), so an "ERROR" inside its message no longer
  counts, and neither does `?level=error` in an address. Each line is judged on its own: the indented
  lines of a traceback still show only under ALL.
