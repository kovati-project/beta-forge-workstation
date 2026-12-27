- A waiting time that is not a whole number of seconds (`60s`, `1.5`), for example in
  `PHASE08_TIMEOUT` or `PHASE13_AUTHENTIK_TIMEOUT`, no longer leaves a deploy script waiting for
  ever when a service is down, or ends the wait at once. The script names the setting and the
  value, uses that setting's default, and goes on. The same holds for `PHASE03_MODEL_TIMEOUT`,
  `PHASE03_EMBED_TIMEOUT`, `AUTHENTIK_WAIT_TIMEOUT` and `PHASE10_SCRAPE_WAIT`.
- `LOADOUT_SWITCH_WAIT` with more than six digits now gets a warning and the default.
