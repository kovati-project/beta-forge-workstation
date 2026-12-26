- Why a stored custom loadout was left out (`skipped` in `GET /loadouts/catalog`, and the
  switch refusal while such a loadout is active) no longer carries exception text. An
  unreadable custom loadouts file, unreadable compose files or an unexpected error in one
  entry now give a fixed reason ending "see the loadout-manager log", and the path, YAML
  parser message or error goes to the log. Problems with the stored spec itself (an
  unknown service, a bad field) are still named.
