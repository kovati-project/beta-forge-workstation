- `scripts/healthcheck.sh` and `scripts/predeploy-check.sh` check that Authentik has an owner
  account, as they already do for n8n, Open WebUI and Dify. While it has none, the health check
  fails, also in the runs by its timer, and names the page to create the account on;
  `predeploy-check.sh` lists it as `OPEN`, and its exit status does not change. After the
  first `deploy-phase13.sh` the health check therefore fails until the account is created. The
  check reads Authentik's database (`authentik-postgres`) and changes nothing.
