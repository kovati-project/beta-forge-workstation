- A value of the wrong type in `state.json` no longer makes `/health` and `/status` fail:
  it is left out and the rest is kept. `GET /status` says in `state_not_read` when the
  file could not be read (in full), and every page of the UI shows a notice until a
  loadout is started or stopped.
- A scheduled switch whose `enabled` in the schedule file is not `true` or `false` (the
  text `"false"`, for example) no longer runs; it is shown as off, with a warning.
