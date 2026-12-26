- A scheduled loadout switch that fails now raises a warning. loadout-manager exports
  `loadout_scheduled_switches_total{result="success"|"failure"}` (refused, not
  started, or the switch failed all count as failure) and
  `loadout_scheduled_switch_last_failure_timestamp_seconds`, and the new
  `ScheduledSwitchFailed` alert fires for an hour after a failure, with a runbook
  section in [docs/runbooks/alerts.md](docs/runbooks/alerts.md#scheduledswitchfailed).
