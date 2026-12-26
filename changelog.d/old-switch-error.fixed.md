- The message saying why a loadout switch or stop failed is no longer read out by screen
  readers again each time you open the Dashboard or the Loadout page. It stays on the page,
  and is read out once: when the failure happens, or, if you were on another page, when you
  first open one of those two. The same failure happening again is read out again. To tell
  the two apart, `GET /status` and `/ws` now report `last_error_at`, the time `last_error`
  was set.
