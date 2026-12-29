- `healthcheck.sh` warns when the last `update.sh` did not finish, or the checkout is not
  what it last applied, instead of reporting all services healthy. Where it is safe it
  gives the command: `update.sh --to <the checked out commit>`, which pulls nothing newer.
  Changes that need no applying (docs, scripts, tests) do not count.
- `healthcheck.sh` fails for every service of the active loadout that does not run (before,
  only vLLM, ComfyUI, rembg and Kohya). An Axolotl job that ended with exit code 0 is a
  warning. It also warns when Caddy or Langfuse is deployed but not running.
- `healthcheck.sh` and `predeploy-check.sh` no longer wait for ever when Docker hangs: they
  say "Docker does not answer" and exit 1 (`DOCKER_CALL_TIMEOUT`, default 30 s). The health
  check service also has a time limit; to add it to an installed one, run
  `sudo bash scripts/setup-systemd-service.sh` again.
