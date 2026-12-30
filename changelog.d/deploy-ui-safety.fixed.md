- `deploy-ui.sh`: if the run fails or is interrupted after it stopped the
  Loadout Manager, it now says so and gives the command that starts it again.
- `deploy-ui.sh --docker-only` stops when the web UI has not been built, instead
  of deploying a Loadout Manager without its web page.
- `deploy-ui.sh` checks the settings file (`docker/.env`) first, except with
  `--build-only`.
- `deploy-ui.sh` no longer runs as root or with `sudo`; run it as your own user.
  This also applies to its step in an update started with `sudo`.
- `deploy-all.sh`: after a failed phase that ends the run, or an interrupted
  run, it names the phases that did not run and the command to go on. After a
  failed phase it no longer lists the service addresses.
