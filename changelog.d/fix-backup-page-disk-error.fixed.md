- Settings > Backups: when the backup folder is missing or cannot be read,
  `GET /api/backup/config` no longer fails with a 500. It still reports the
  backup timer and schedule, and says in `runs_error` that the backups cannot be
  listed; the page shows that message. The cause is in the loadout-manager log.
