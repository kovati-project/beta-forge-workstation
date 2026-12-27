- Whisper no longer shows as running in the services list while a failure is
  known and `/api/ps` times out, is missing (404/405) or is still being asked,
  or a check transcription has given no answer.
- A malformed `/api/ps` answer after an outage no longer drops
  `loadout_service_degraded` for Whisper back to 0.
