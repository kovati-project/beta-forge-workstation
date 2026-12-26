- Why a stored custom loadout was left out (`skipped` in `GET /loadouts/catalog`, and the
  switch refusal while such a loadout is active) no longer carries exception text. A custom
  loadouts file or compose files that cannot be read (an OS error with its path), or an
  unexpected error in one entry, now give a fixed reason ending "see the loadout-manager
  log", and the error goes to the log. A YAML parse error is still named by kind, file name
  and position, and problems with the stored spec itself (an unknown service, a bad field)
  are still named.
