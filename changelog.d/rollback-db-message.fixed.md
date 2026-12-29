- The answer to a rollback of a database container put "restore the data" before
  the recreate, which is the wrong way round for a PostgreSQL dump. It now gives
  both ways: a copy of the data goes in before the recreate, a dump goes into the
  recreated, empty database before the services that use it start. It also says why
  the old container must not be started in between, and to copy an old backup run
  out of the backup folder first, as the new backup may delete it.
