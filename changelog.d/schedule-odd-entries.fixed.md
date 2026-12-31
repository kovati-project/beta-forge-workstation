- A schedule entry that could never run (an impossible time or day, the same id as
  another entry at the same time) or whose loadout had gone was listed like any
  other. `GET /schedule` now says what is wrong in `problems` on that entry; the
  schedule file is not changed. An entry can also no longer be added for a loadout
  while that loadout is being deleted.
