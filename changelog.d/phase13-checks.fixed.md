- `deploy-phase13.sh` now reloads Caddy every time it finds it already running
  (not when it has just recreated the container, which reads the file anyway).
  Before, a new Caddyfile that was copied but not loaded (a failed reload or an
  interrupted run) stayed unused, because the next run saw the file was up to
  date. A newly started Caddy that does not stay up is now a warning, not a success.
- `deploy-phase13.sh` shows Caddy's reason when the Caddyfile does not validate or
  the reload fails, and reports what `caddy trust` really did instead of always
  saying a certificate was generated.
- `validate-phase13.sh` and `security-hardening-audit.sh` look for Caddy's local CA
  where the container keeps it (under `/data/caddy/certs`), and say "cannot tell"
  when only root can look there.
- Both now read the SSH password login settings the way `sshd` does, with its
  included files and `Match` blocks, and say "not checked" when they cannot tell
  for certain. Before, they read one file, so the answer could be wrong. A new
  warning can appear if keyboard-interactive login is on.
- `validate-phase13.sh` no longer says the compose files are valid when some of them
  do not render; it names those.
- `docs/configuration.md` lists the waiting-time settings of the scripts, such as
  `PHASE08_TIMEOUT` and `PHASE13_AUTHENTIK_TIMEOUT`, with their defaults.
