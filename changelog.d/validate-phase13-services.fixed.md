- `validate-phase13.sh` also checks Caddy and the Authentik worker, and whether a
  running container is healthy. It reads the Caddyfile that Caddy uses
  (`/data/caddy/Caddyfile`), says when it differs from the one in the checkout, and asks
  Caddy for two addresses without a session: both must ask for a sign-in.
  `deploy-phase13.sh` now waits until Authentik is ready, not only until it answers.
