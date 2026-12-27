- **Update Images** now reports the databases you have to update by hand just before it
  recreates Caddy. It reported them afterwards, so if you had opened the web UI through
  Caddy, the connection could drop first and you never saw them.
