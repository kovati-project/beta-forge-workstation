- CI runs the loadout-manager tests in four processes, which wins back the time
  that measuring coverage adds (#682). The reverse-order job stays in one process.
  A file in a new subfolder of `api/` now counts towards coverage too.
