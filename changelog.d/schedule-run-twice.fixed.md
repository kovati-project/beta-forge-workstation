- A scheduled loadout switch could run a second time when loadout-manager
  restarted within the minute it was due, also over a loadout activated by hand
  in between. It now runs once. A switch that a restart interrupted is not run
  again, and is now also named in the log and the Activity feed.
