- **Roll back** is now reported as done only when the recreated service stays up: healthy or, without
  a healthcheck, running on one start time for `DB_STABLE_INTERVAL` seconds. A service that
  crash-loops after the rollback is reported as a failed rollback. The check waits up to
  `DB_WAIT_TIMEOUT` seconds, and at least 180, so a rollback can take longer than before and a
  service that is very slow to start can be reported as failed although it comes up later.
  A crash-looping `authentik-worker` is now rolled back with `authentik`; it was left on the newer image.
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
