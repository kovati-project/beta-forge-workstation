- **Roll back** is now reported as done only when the recreated service stays up: healthy or, without
  a healthcheck, running on one start time for `DB_STABLE_INTERVAL` seconds. A service that
  crash-loops after the rollback is reported as a failed rollback. The check waits up to
  `DB_WAIT_TIMEOUT` seconds, and at least 180, so a rollback can take longer than before and a
  service that is very slow to start can be reported as failed although it comes up later.
  A crash-looping `authentik-worker` is now rolled back with `authentik`; it was left on the newer image.
