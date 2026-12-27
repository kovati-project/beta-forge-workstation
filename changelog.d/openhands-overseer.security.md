- The OpenHands overseer's API (#291, owner decision 2026-12-25) is published on
  `127.0.0.1:3004` only; the branch it comes from published it on all interfaces. Other
  machines reach it through Caddy at `https://overseer.ai.local`. A `/tasks` request with
  a Bearer header (any value) skips Authentik (Caddy strips any client-sent
  `X-Authentik-*` headers on that route), and the overseer checks the token, which guards
  every route but `/health`. Every other request, including `/health` and paths with dot
  segments or %-escapes, needs an Authentik session. `scripts/overseer.py` defaults to
  that address with verified TLS (Caddy's internal root, in the system trust store or in
  `OVERSEER_CA_FILE`); `OVERSEER_URL` overrides it. `setup-ufw.sh` opens no rule for 3004.
  Host probes use `http://localhost:3004/health`.
