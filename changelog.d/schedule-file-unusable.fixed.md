- When the file with the scheduled switches is damaged, no scheduled switch runs,
  and until now only the log and the schedule itself said so. The Activity feed now
  says so, says it again if the reason changes, and says when the file can be used
  again, and the new
  `ScheduleFileUnusable` alert fires after 5 minutes. If the file has been emptied
  although switches were scheduled, the Activity feed says that too. Both are
  noticed when the Loadout Manager starts, not while it is running with a schedule
  it has already read.
