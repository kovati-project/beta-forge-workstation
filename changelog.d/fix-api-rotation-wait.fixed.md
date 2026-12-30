- Saving a setting or rotating a secret while Docker does not answer no
  longer holds Stop and every loadout switch off for minutes. Asking whether
  each service runs (`docker compose ps`) gets 60 s, and once one has gone
  unanswered the other services are not asked, so a hung Docker costs one
  60 s wait, not 180 s per service. The save answers that the value was saved
  but not applied (a rotation: partial), says when a database password has
  already changed, and gives what to recreate once Docker answers (Redis
  first; for a stopped training job, nothing until its log has been read).
