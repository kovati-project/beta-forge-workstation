- Tools: a service card's log panel keeps following the logs after the stream drops, as it does when the service restarts.
  It shows "disconnected, reconnecting…" and reopens the stream after the log viewer's back-off (2 s doubling to 30 s), without repeating lines already shown.
  It follows only while the container is up: a stopped service shows its last lines and "not following", and following starts again when it runs.
