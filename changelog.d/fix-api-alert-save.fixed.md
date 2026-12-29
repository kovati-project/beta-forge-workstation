- Alert webhook: when the alert history cannot be saved (a full disk, say),
  `POST /api/alerts/webhook` answers 503, with the disk-full advice when that is
  the cause, instead of 200 "recorded", so Alertmanager sends the notification
  again. The retry does not record the alert twice, and the notification
  channels get it once.
- Alerts: half a surrogate pair (`"\ud800"`) in an alert's labels or
  annotations no longer makes `GET /api/alerts` and `/api/alerts/history`
  answer 500; it is shown as U+FFFD.
