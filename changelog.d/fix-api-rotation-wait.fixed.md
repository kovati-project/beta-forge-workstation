- Saving a setting or rotating a secret while Docker does not answer no
  longer holds Stop and every loadout switch off for minutes. Asking whether
  each service runs (`docker compose ps`) now gets 15 s, not the 180 s of a
  recreate, and once one has gone unanswered the other services are not asked.
  The save answers that the value was saved but not applied (a rotation:
  partial), with what to recreate once Docker answers.
