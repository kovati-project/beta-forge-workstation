- When the file with the scheduled switches is damaged, no scheduled switch runs,
  and until now only the log and the schedule itself said so. The Activity feed now
  says it, once, and again when the file can be used, and the new
  `ScheduleFileUnusable` alert fires after 5 minutes. If the file has been emptied
  although switches were scheduled, the Activity feed says that too.
