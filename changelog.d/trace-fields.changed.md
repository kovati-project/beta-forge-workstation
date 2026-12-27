- `GET /api/traces` takes `name` (the exact trace name) and answers 400 to `model`
  and `status`. Neither ever worked: `model` was ignored by Langfuse and `status`
  matched no trace. A script that sends one of them has to drop it; an empty
  `model=` or `status=` is still accepted.
- `start_date` and `end_date` of `GET /api/traces` take a full date and time with
  an offset, such as `2026-06-01T00:00:00Z`. A plain date (`2026-06-01`), which
  the API described, never worked and was answered 502; it is now a 400 that
  names the format.
