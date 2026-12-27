- `-h` / `--help` now prints a usage text and does nothing else in
  `deploy-phase08.sh`, the phase 03, 08 and 10 validate scripts and
  `reset-secrets.sh` (`bash scripts/deploy-phase08.sh --help` used to start the
  deploy, and `reset-secrets.sh --help` asked whether to reset). These scripts
  now refuse any other argument with exit 2 before doing anything; they used to
  ignore it.
- `validate-phase10.sh` now runs with `set -u` and `pipefail`: a variable that
  does not exist stops it instead of being read as empty. A `PHASE10_TIMEOUT`
  that is not a whole number of seconds (`10m`, `1.5`) is warned about and the
  default is used; it used to make the script wait forever when a service was down.
