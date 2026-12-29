- One bad entry in `profiles.yaml` or a compose file no longer makes pages fail with a 500:
  the loadout is left out and named, and an unreadable `profiles.yaml` or `docker/.env` now
  answers 503 naming the file.
