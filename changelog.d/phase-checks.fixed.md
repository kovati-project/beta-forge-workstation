- Phase 9 run again after a failed first start of PostgreSQL (a busy port, Ctrl-C) no longer takes
  the existing volume for an initialised database: it makes `init.sql` readable, waits for the first
  start and closes the file again. It looks for `PG_VERSION` in the volume; if it cannot look, it
  says so and leaves the file closed. It also warns when PostgreSQL lacks the role or database of
  an app, which a first start cut short later on leaves behind.
- Phases 8 and 13 no longer count a container that is restarting after a crash as running. They
  watch the containers for 5 to 10 seconds. A container that stays up longer than that between two
  crashes can still pass.
- Phase 9 waits for Langfuse instead of asking once, and ends with a warning if it never answers.
