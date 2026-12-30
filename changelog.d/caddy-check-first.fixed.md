- Changing the Caddyfile by hand: the steps in docs/runbooks/authentik-https.md, the
  one-time host steps in docs/runbooks/caddy-subpaths.md and the pending upgrade note for
  the overseer now require checking the file before it is copied. A new section, "Changing
  the Caddyfile" (caddy-subpaths.md), says how to check it, how to go back to the earlier
  file, and what to do while Caddy is not running. After a failed reload
  `deploy-phase13.sh` no longer suggests restarting Caddy, which still runs the old config.
- docs/runbooks/metrics.md: Caddy's metrics do not say whether an app is up.
