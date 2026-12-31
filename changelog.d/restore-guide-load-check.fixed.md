- The database load steps of the new-machine restore guide and of the troubleshooting runbook now
  check every database of the server before they load, as the command in `MANIFEST.txt` does: a
  missing database is fine, and nothing is loaded while any database has tables or cannot be read.
  The check before a load in the rollback section of the deploy page lists every database too.
