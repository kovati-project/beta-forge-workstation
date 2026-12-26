- CPU load on the Dashboard and Monitor (`GET /api/metrics/system`) is now one
  reading shared by all clients, so a second open dashboard or API client no
  longer gets a value measured over a few milliseconds. After 30 seconds without
  a new reading, the next one shows the current load, sampled for 0.2 seconds,
  not the average over the whole pause.
