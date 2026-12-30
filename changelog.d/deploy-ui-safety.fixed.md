- `deploy-ui.sh`: if the run fails or is interrupted after it stopped the
  Loadout Manager, or with the manager already stopped, it now says so and gives
  the command that starts it.
- Ctrl-C during the build or the restart of the Loadout Manager stops `update.sh` too.
- `deploy-ui.sh --docker-only` stops when the web UI has not been built, instead
  of deploying a Loadout Manager without its web page.
- `deploy-ui.sh` checks the settings file (`docker/.env`) first, except with
  `--build-only`.
- `deploy-ui.sh` and `update.sh` no longer run as root or with `sudo`; run them as
  your own user. `update.sh` stops before it changes anything. If an earlier
  `sudo` run left files of root in the checkout, the message gives the command
  that gives them back.
- `deploy-all.sh`: after a failed phase that ends the run, or an interrupted
  run, it names the phases that did not run and the command to go on. After a
  failed phase it no longer lists the service addresses.
