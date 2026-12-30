- `security-hardening-audit.sh` checks Authentik and Caddy the way `validate-phase13.sh`
  does: the worker and the Caddy container too, whether they are healthy, the Caddyfile
  that Caddy uses (`/data/caddy/Caddyfile`), and whether Caddy asks for a sign-in. What is
  missing there is now a failed check, no longer a warning, and so is an Authentik that is
  not ready.
- Both scripts still recognise a site in the deployed Caddyfile after its address line was
  edited (a second address, or a comment behind the `{`).
