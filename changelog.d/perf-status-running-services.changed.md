- `GET /status` (polled every 3 s by each visible tab) no longer runs a `docker ps`
  process while a service of the active loadout is left out (`DISABLED_SERVICES`).
  It asks Docker directly, as the other pages already do. Measured on a development
  machine in that state: about 19 ms per request before and 7 ms after, and CPU time
  about 26 ms before and 3 ms after, which at 3 s polling is about 30 s of CPU an
  hour saved per visible tab. The answers are unchanged.
