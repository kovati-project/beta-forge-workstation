- When it can't be told whether a write of `docker/.env` is unfinished, a scheduled
  switch now records that reason instead of "an error". A failed switch still says what
  failed and that the loadout before it was not restarted, and the assistant's chat goes
  on with the reason instead of ending with a 503.
