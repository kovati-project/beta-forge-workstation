- A waiting time that is not a whole number of seconds (`60s`, `1.5`), for example in
  `PHASE08_TIMEOUT` or `PHASE13_AUTHENTIK_TIMEOUT`, no longer leaves a deploy script waiting for
  ever when a service is down, or ends the wait at once. The script names the value, says which
  time it uses instead, and goes on. This also covers `PHASE03_MODEL_TIMEOUT`,
  `PHASE03_EMBED_TIMEOUT` and `AUTHENTIK_WAIT_TIMEOUT`.
