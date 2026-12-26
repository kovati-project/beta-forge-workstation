- A scheduled loadout switch that fails now raises a warning. loadout-manager exports
  `loadout_scheduled_switches_total{result="success"|"failure"}` (refused, not
  started, the switch failed, or interrupted by a restart of loadout-manager all
  count as failure) and `loadout_scheduled_switch_last_failure_timestamp_seconds`.
  The new `ScheduledSwitchFailed` alert stays up for 12 hours after a failure, so a
  failed switch in the night still shows in the morning, with a runbook section in
  [docs/runbooks/alerts.md](docs/runbooks/alerts.md#scheduledswitchfailed).
