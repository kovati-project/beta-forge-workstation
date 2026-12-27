- `deploy-ui.sh`, `deploy-phase06.sh` and `start-all.sh` (and `update.sh`, which runs the first) no longer
  restart the Loadout Manager while it is in the middle of other work that a restart cuts off: a secret
  rotation, an image update or rollback, a config update, a service start, stop or restart, or the setup
  wizard's image pull. They wait for it as they do for a loadout switch, and name it; `GET /status` reports
  it in `busy`. The limit is the same `DEPLOY_UI_SWITCH_WAIT`. A manager from before this change does not
  report it, so the restart that brings this change in does not wait for it yet.
- A model download is not waited for, as it can take hours. The scripts now say that the restart stops
  it, and `GET /status` reports it in `restart_stops`. Start it again afterwards; what it has fetched is
  kept.
