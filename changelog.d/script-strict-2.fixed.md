- `-h` / `--help` on `deploy-phase11.sh`, `validate-phase11.sh`,
  `validate-phase13.sh`, `security-hardening-audit.sh` and `healthcheck.sh` now
  prints a usage text and does nothing else (`bash scripts/deploy-phase11.sh --help`
  used to start the deploy). These scripts now refuse any other argument with exit 2
  before doing anything; they used to ignore it.
- The same five scripts now run with `set -u`: a variable that does not exist stops
  the script instead of being read as empty. What they do after a failed command or
  check is unchanged.
