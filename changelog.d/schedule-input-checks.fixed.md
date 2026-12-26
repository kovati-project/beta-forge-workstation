- `POST /schedule` checks the type of every field. `enabled` must be a JSON boolean: the
  string `"false"` was stored as enabled. A `profile` that is a list or an object answered
  500. A missing or wrongly typed field and an unknown loadout are now refused with 422
  (an unknown loadout was 404, a missing `profile` or `time` 400); an unusable `time` or
  day number is still 400. Entries already saved are not changed: check `GET /schedule`
  for one that was meant to be disabled.
