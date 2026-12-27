- `healthcheck.sh` gives each HTTP probe at most 10 seconds. A service that accepted
  the connection and never answered could hang it, and the end of `start-all.sh`
  with it.
