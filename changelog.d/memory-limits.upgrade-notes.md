- Containers get their memory limit when they are recreated. Check `docker stats --no-stream`
  under load first; a host that needs more for a service sets its `_MEM_LIMIT` in
  `docker/.env` before updating. `scripts/update.sh` recreates the running non-GPU,
  non-database services of the changed stacks: expect short restarts of Caddy, Authentik,
  the monitoring stack and the others, both Redis containers (authentik-redis, dify-redis)
  included.
- n8n is restarted, which can interrupt running executions (it waits up to 30 s for them).
  Running Dify jobs and OpenHands conversations can be interrupted the same way.
- loadout-manager is rebuilt and restarted through `scripts/deploy-ui.sh` (`update.sh` runs
  it because files under `loadout-manager/` changed). During a loadout switch it waits, and
  after 10 minutes refuses: update when no switch is running, or run `update.sh` again.
- A service that is stopped and left stopped (e.g. Dify), or was never created, gets its
  limit when `docker compose up` next brings it up; `docker start` keeps the old container.
