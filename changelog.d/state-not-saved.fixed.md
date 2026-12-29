- When the loadout manager cannot save which loadout is running (a full disk, for
  example), `GET /status` now says why in `state_not_saved` and every page of the
  UI shows a notice: after a restart, the loadout saved before would come back.
  The save is tried again about every 30 seconds, and the notice goes away once
  it works. Until now this was only a warning in the log.
