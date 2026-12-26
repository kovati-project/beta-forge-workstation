- List endpoints refuse an out-of-range count with 422 (`{"detail": {"message", "errors"}}`),
  as `GET /api/traces` does, instead of clamping it or taking any value:
  `GET /api/operations/logs?limit=` 1..500 (the `docker logs --tail`),
  `GET /api/admin/auth-logs?limit=` 1..200, `GET /api/models/hf/search?limit=` 1..50,
  `GET /api/backup/history?n=` 1..1000 (no maximum before; a negative `n` gave an empty
  list), and `GET /api/backup/job?n=` and `GET /api/setup/provision/job?n=` 0..5000 (no
  bounds before). Defaults are unchanged; the web UI sends only values in range.
