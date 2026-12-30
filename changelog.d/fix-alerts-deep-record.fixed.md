- Alerts: one record in the alert history file nested too deeply (a damaged
  file) no longer makes the Alertmanager webhook fail on every delivery; it is
  counted as damaged and set aside with the file, and the other alerts are
  still served. While the alert history cannot be saved, the same notification
  is passed on to the notification channels about once an hour instead of only
  once: Alertmanager sends it again every 5 minutes, and a retry cannot be told
  from a reminder. An alert without a readable start that fires again after it
  was resolved gets a new record. The log line for a failed history write names
  the error (ENOSPC, EACCES...).
