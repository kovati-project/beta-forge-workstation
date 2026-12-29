- A byte that is not UTF-8 in `docker/.env`, even in a comment, no longer gives
  a bare 500 on the Settings, Secrets and MCP pages, a settings change or a
  secret rotation, and no longer breaks Stop, a loadout switch, a service start
  or restart, or an image update half way. They answer 503 with the same message
  as the setup wizard before anything is stopped, started or written; a run
  that finds the file damaged later fails with that message. Neither the answer
  nor the log quotes the file.
- The Users, Traces, Storage and model download pages say that `docker/.env`
  cannot be read instead of that a token or key is not configured. A rotation
  of every secret that finds the file damaged half way names the keys it wrote
  and the services it could not recreate.
