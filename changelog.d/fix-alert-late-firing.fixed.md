- Alerts: a firing notification that Alertmanager delivers after the alert's
  resolve (a retry after the webhook answered 503, or a late delivery) no longer
  turns the ended alert back to "firing" with its old end time and duration. The
  alert history keeps it resolved, Monitor no longer shows it as active while
  Alertmanager cannot be reached, and the email/webhook notifications do not
  send "FIRING" for it after its "RESOLVED". The same alert firing again later
  (a new start) is still recorded as a new occurrence.
