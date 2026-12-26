- Tests that limited a run to a number of seconds now check how its time grows
  with the input, or wait for an event instead of a delay, so a slow CI runner or
  coverage measurement no longer fails them.
