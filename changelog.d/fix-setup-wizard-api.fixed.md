- The setup wizard can be finished on a new machine. Step 4 no longer needs the
  `wg` program, which the loadout-manager image does not have: the WireGuard key
  pair is made in the API (a key already stored is reused as before). Step 6 no
  longer counts a one-shot init container that exited with code 0 as failed; one
  that exited with another code still fails.
- Going back to the wizard's network step, or running the wizard again, no longer
  switches Caddy back on: the saved choice is shown (new
  `GET /api/setup/network`), and `POST /api/setup/network` without
  `enable_caddy` keeps it.
- `POST /api/setup/recommend` and `POST /api/setup/network` check their bodies:
  a value of the wrong type or size is a 422 (before, a 500, or for
  `enable_caddy` Caddy was switched off).
- A `docker/.env` that cannot be read gets a 503 that says so from the setup
  endpoints, not a generic 500 or a cut-off check stream.
- The setup wizard's memory, VRAM and disk sizes are in GiB, like the rest of
  the UI. `POST /api/setup/probe` keeps its field names (`ram_gb`, `vram_gb`,
  `total_gb`, ...), now divided by 1024³.
