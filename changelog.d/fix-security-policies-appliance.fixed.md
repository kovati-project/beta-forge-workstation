- Admin › Security Policies reports whether API access really requires credentials:
  `GET /api/admin/security-policies` now gives `require_auth` true when
  `LOADOUT_REQUIRE_AUTH` is on *or* `KOVATI_OS_MODE=appliance` (which enforces sign-in
  whatever the switch says), and a new `require_auth_source` (`env`, `appliance`, `both`
  or null) that the page shows, e.g. "Yes (appliance mode)" (#723).
