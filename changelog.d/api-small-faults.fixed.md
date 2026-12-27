- **Roll back** is now reported as done only when the recreated service is healthy or, without a
  healthcheck, has run for half a minute without a restart (`DB_STABLE_INTERVAL` seconds if that is
  longer). A service that keeps restarting sooner than that is reported as a failed rollback; a crash
  later than that is not noticed. A crash-looping `authentik-worker` is now rolled back with
  `authentik`; it was left on the newer image.
- A rollback can therefore take much longer than before. It waits at least 180 seconds (or
  `DB_WAIT_TIMEOUT` if that is longer), and up to 900 when the service's healthcheck allows that long,
  and a service that does not come up may only be reported at the end of the wait. Switching loadouts,
  Stop, Update Images, another rollback and actions on that service are refused meanwhile. If the
  service is still starting at the end, or Docker does not answer, the rollback is reported as not
  confirmed yet: look at the service before rolling back again, which starts it from zero.
- When the recreate step of a rollback fails after the service's container was already made from the
  previous image, the image reference now stays on that image instead of being moved back to the newer
  one. The error says which image the reference points at and how to get the newer one back.
- The health check now logs why it could not read the data disk. When a data disk mount fails, it and
  the diagnostics report the disk as unknown; before, the container's own file system could be
  measured in its place and read as healthy.
- Reading the alert channels or the alert routing no longer hangs on a file that does not answer:
  after 10 or 5 seconds the request ends with an error.
- Label Studio's message for an empty `LABEL_STUDIO_PASSWORD` no longer says to run
  `scripts/init-secrets.sh`, which would replace every secret. It says to set that one value.
