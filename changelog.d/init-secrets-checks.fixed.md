- `init-secrets.sh` reported `init.sql` as rendered when writing it had failed, for
  example on a full disk, and could leave it cut short. It now keeps the old file,
  stops, and says how to finish without generating new secrets.
- `init-secrets.sh` dropped the saved registry token when only a GitHub username was
  entered. It now asks again when one of the two answers is missing.
- `init-secrets.sh` and `deploy-phase09.sh` no longer advise a full `init-secrets.sh`
  run, which replaces every secret, when only a rendered file is missing.
