- A scheduled loadout switch that was skipped because loadout-manager was down in
  its minute (restart, reboot, deploy), or because the machine slept, left no
  trace. It is now reported once, in the log and in the Activity feed, and
  `GET /schedule` shows `last_missed` and `missed_count` on the entry. It is still
  not run late, and it does not raise the `ScheduledSwitchFailed` alert. Reporting
  starts with the first scheduler pass after the update: a run skipped before that
  is not reported.
