- `GET /api/traces` with `min_latency`, `max_latency` or `status` filtered only the
  page it had fetched, so matches on other pages were missed and `total` counted
  unfiltered traces. It now reads Langfuse's pages until the page of matches is full
  (at most 2000 traces); `total` counts matches, and `total_is_lower_bound` is true
  when there may be more.
- `/api/voice/transcribe`, `/api/voice/models` and `/api/voice/voices` answer 502,
  not 500, when Whisper or Piper sends something that is not the expected JSON.
