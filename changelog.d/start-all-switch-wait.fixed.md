- `start-all.sh` no longer recreates the Loadout Manager in the middle of a loadout switch, which left
  the GPU stacks half switched. It waits for the switch first (`DEPLOY_UI_SWITCH_WAIT`, default 600
  seconds, and never more than the boot unit's time limit leaves, 6 minutes at most). If the switch has
  not finished by then, it leaves the manager as it is, starts the other stacks and exits non-zero; run
  it again once the switch is done. A manager that is not running does not hold it up.
- `start-all.sh`, `deploy-ui.sh` and `deploy-phase06.sh` no longer take one slow or failed answer of the
  manager during a switch to mean that the switch is over.
- In appliance mode the manager answers `GET /status` only with an API key. These scripts now send
  `LOADOUT_API_KEY` (environment or `docker/.env`) for it, so they see a running switch there too.
  Without a key the manager accepts, they warn that a switch cannot be seen, and restart it as before.
