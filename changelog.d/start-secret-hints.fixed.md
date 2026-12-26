- Starting a service that lacks a secret in `docker/.env` no longer advises the full
  `scripts/init-secrets.sh`, which offers to replace every secret. The message names the mode that
  adds only that key where there is one, and otherwise says to add it by hand, with a note
  where the service's existing data still holds the old value.
