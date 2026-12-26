- Containers get their memory limit when they are recreated, which `scripts/update.sh` does
  for the non-GPU, non-database services of the changed stacks: expect short restarts of
  Caddy, Authentik, the monitoring stack and the others. Check `docker stats --no-stream`
  under load first; a host that needs more for a service sets its `_MEM_LIMIT` in
  `docker/.env` before updating.
