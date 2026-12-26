- The log viewer opens on a service that has a log: the Loadout Manager, or
  else the first running service, instead of axolotl, which has no container
  between training runs. Services without a container are no longer offered.
- The log viewer's ERROR, WARN and INFO filters read the level the way
  `GET /api/operations/logs` does: a whole word in capitals (`ERROR`,
  `CRITICAL`, `FATAL` ...) or a `level=` field. A line such as "no errors
  found" or `error_count=0` is no longer counted as an error. Lines marked
  only with an emoji (❌, ⚠) have no level, as in the API.
