- `docs/runbooks/alert-notifications.md` now says where alerts show up in the
  UI: the alert history is on Monitor → Alerts and the activity feed on the
  Dashboard (it said both were on the Monitor page).
- The GPU temperature steps in the troubleshooting runbook start with the least
  disruptive step: let a planned job finish, then stop only the service on the
  hot card (`POST /api/services/<service>/stop`, or its switch on the Tools
  page). `/stop` comes last, with a warning that it takes down every GPU stack
  and ends a training run. A new test keeps both in place.
