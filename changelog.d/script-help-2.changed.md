- `-h` / `--help` now prints a usage text and does nothing else in
  `deploy-phase08.sh`, the phase 03, 08 and 10 validate scripts and
  `reset-secrets.sh` (`bash scripts/deploy-phase08.sh --help` used to start the
  deploy, and `reset-secrets.sh --help` asked whether to reset). These scripts
  now refuse any other argument with exit 2 before doing anything; they used to
  ignore it.
