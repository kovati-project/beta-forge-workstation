- Monitor > Traces: the Model column was always empty, the score column always a
  dash, and "Filter by model" filtered nothing, because Langfuse's list of traces
  has no model and no score values. The columns are now Name (the name of the
  trace) and Scores (how many it has), and the filter is by name: type the whole
  name, part of it finds nothing. The two token columns, which were always a dash
  for the same reason, are gone.
- `GET /api/traces` with a `limit` above 100 and no latency filter answered 502,
  because Langfuse gives at most 100 traces per request. It now asks for them 100
  at a time.
