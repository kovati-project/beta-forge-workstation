- Changing the Caddyfile: the runbooks now have checking the file as a required step before
  it is copied or reloaded, and say how to go back to the earlier one
  (docs/runbooks/caddy-subpaths.md, "Changing the Caddyfile"). After a failed reload
  `deploy-phase13.sh` no longer suggests restarting Caddy, which still runs the old config.
- docs/runbooks/metrics.md: Caddy's metrics do not say whether an app is up.
