- Phase 9 run again after a failed first start of PostgreSQL (a busy port, Ctrl-C) no longer takes
  the existing volume for an initialised database: if the volume is empty, it makes `init.sql`
  readable, waits for the first start and closes the file again. If it cannot look into the volume,
  or finds files but no usable `PG_VERSION`, it says so and leaves the file closed. It no longer
  suggests removing a volume that was there before the run. It also warns when PostgreSQL lacks the
  Langfuse or Dify role or database, which a first start cut short later on leaves behind.
- Phases 8 and 13 no longer count a container that is restarting after a crash as running. They
  watch the containers for 5 to 10 seconds. A container that stays up longer than that between two
  crashes can still pass.
- Phase 9 waits for Langfuse instead of asking once, and ends with a warning if it never answers.
