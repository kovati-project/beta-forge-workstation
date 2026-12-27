- The OpenHands overseer recognises more forms of credentials: JSON with escaped quotes,
  `curl -u`, `mysql -p`, `sshpass -p`, `PASS=`, and passwords that contain a comma or an
  `@`. It now also redacts the task text, notes and file names in digests, the final
  report, the task list and task details of its API, and parts of its own log. This is
  best effort, not a guarantee.
- When a conversation cannot be stopped, the overseer's log names its ID, and the runbook
  says how to clear it.
