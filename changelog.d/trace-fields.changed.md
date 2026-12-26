- `GET /api/traces` takes `name` (the exact trace name) and answers 400 to `model`
  and `status`. Neither ever worked: `model` was ignored by Langfuse and `status`
  matched no trace. A script that sends one of them has to drop it; an empty
  `model=` or `status=` is still accepted.
