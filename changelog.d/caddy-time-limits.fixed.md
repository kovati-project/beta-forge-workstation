- Web addresses (Caddy) time limits, set on purpose (docs/runbooks/caddy-subpaths.md, "Time limits"):
  - A paused browser download, or a large upload over a connection that drops for a moment, is no longer cut after 60 seconds. A client that stops sending is let go after 10 minutes, one that stops taking an answer after 1 hour.
  - When Authentik accepts the connection but never answers, pages behind sign-in no longer load for ever: the request ends in an empty 504 after 90 seconds and stays refused.
  - Stopping or restarting Caddy with an open stream no longer refuses connections for Docker's whole stop time and then kills Caddy: open requests get 5 seconds. A reload cuts no upload, download or stream; as before, it closes open WebSockets.

  Applies once the new Caddyfile is copied to the host and Caddy is reloaded.
