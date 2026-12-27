- **#276, #291 (OpenHands overseer).** It is off by default: without `OVERSEER_API_TOKEN`
  in `docker/.env` there is nothing to do. The new `overseer.ai.local` site in the
  Caddyfile answers as soon as the Caddyfile is copied and reloaded, whether or not the
  overseer runs: a browser is sent to Authentik's sign-in and gets a 502 after it while
  there is no overseer (a `/tasks` request with a Bearer header gets the 502 at once).
  Copying it can wait; until then `update.sh` says that the deployed Caddyfile differs.
  - **To turn it on:** `bash scripts/init-secrets.sh --ensure-overseer-token`, then
    `bash scripts/deploy-phase11.sh`, then the Caddyfile and hosts entry below. See
    [docs/runbooks/openhands-overseer.md](docs/runbooks/openhands-overseer.md).
  - **Caddyfile** (for access from other machines):
    `sudo cp configs/caddy/Caddyfile.security /data/caddy/Caddyfile`, then
    `docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile`
    (validate first as in docs/runbooks/authentik-https.md if you like).
  - **Hosts entry** on every client that uses it: add `overseer.ai.local` to the
    `<workstation-ip>  ai.local ...` line (docs/runbooks/caddy-subpaths.md). The client
    must trust Caddy's internal CA (`/data/caddy/certs/caddy/pki/authorities/local/root.crt`),
    in its trust store or through `OVERSEER_CA_FILE`. Nothing changes in Authentik: the
    domain-level provider covers the new name.
  - **A host that already runs the overseer from its old feature branch** has port 3004
    open to the LAN: recreate it after the Caddyfile and hosts entry with
    `bash scripts/deploy-phase11.sh`. Anything that called `http://<host>:3004` from
    another machine must use `https://overseer.ai.local` instead (`scripts/overseer.py`
    does by default; drop an `OVERSEER_URL` that points at port 3004). A UFW allow rule
    for 3004, if one was added, is now dead (`sudo ufw status numbered`).
  - Check: `bash scripts/healthcheck.sh` passes the overseer. From another machine,
    `:3004` is refused, `python scripts/overseer.py list` works, and
    `curl -s -o /dev/null -w '%{http_code}\n' https://overseer.ai.local/tasks` without a
    token answers 302 (Authentik).
