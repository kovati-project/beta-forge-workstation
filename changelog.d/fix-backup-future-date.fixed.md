- A backup run dated in the future (it ended while the host clock was ahead) no
  longer counts as the last backup, so it cannot keep the "backup overdue" alert
  quiet until real time catches up. Runs up to 5 minutes ahead still count. The run
  stays listed under Settings > Backups and Storage, marked as dated in the future.
- After "Run Backup", the result notice describes the run that just ended, not a
  run dated in the future at the top of the history.
