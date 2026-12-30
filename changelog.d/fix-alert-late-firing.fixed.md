- Alerts: a firing notification for an alert already recorded as resolved,
  with the same start, no longer turns it back to "firing" with its old end
  time and duration. The webhook asks Alertmanager whether the alert is
  active. If it is (Alertmanager resolved it when Prometheus fell silent for a
  while, and it fires again), or if Alertmanager does not answer, the alert is
  reopened with no end, logged and passed on to email/webhook. If not, it was
  an older notification that arrived late (a retry after a 503): the alert
  stays resolved in the history, Monitor does not show it as active while
  Alertmanager cannot be reached, and no "FIRING" is sent after its
  "RESOLVED". Such a late alert is also taken out of a notification that
  carries other alerts, so it cannot replace a "RESOLVED" that still waits to
  be sent.
