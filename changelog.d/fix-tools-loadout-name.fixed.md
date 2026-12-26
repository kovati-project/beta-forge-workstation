- Tools: a service card says "Part of loadout <name>" when the active loadout
  includes the service. `GET /api/services` now sends `managed_by_loadout` (the
  active loadout's name, or null with no active loadout, during a switch, or when
  the loadouts cannot be read). The card's "Managed by loadout" lock, which never
  showed because the field was never sent, is removed: start, stop and restart
  are gated as before. A test now checks that every field the UI reads from that
  reply is sent, and that the mock API sends the same fields (#705).
