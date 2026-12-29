- Alerts: one record in the alert history file nested too deeply (a damaged
  file) no longer makes the Alertmanager webhook fail on every delivery; it is
  counted as damaged and set aside with the file, and the other alerts are
  still served. The same unresolved alert sent again after a failed save is
  passed on to the notification channels as a reminder once Alertmanager's
  retries are over (15 minutes), not dropped. An alert without a readable start
  that fires again after it was resolved gets a new record. The log line for a
  failed history write names the error (ENOSPC, EACCES...).
