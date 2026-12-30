- Settings, Admin, Operations and the setup wizard no longer say "Loading" for ever when the API
  takes a request and never answers: after 30 seconds (35 for what is read through Docker) they say
  that there was no answer. "Run Backup" no longer stays busy when the result cannot be read.
- Operations > Services and > Runbook give the server's reason for a failure instead of only a
  status code, and say so when their list is empty. Services also names the compose files that
  could not be read.
