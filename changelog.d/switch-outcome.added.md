- The Activity feed now has a line for how each loadout switch and each Stop ended,
  by hand or by schedule: started, failed (with the reason, and whether the previous
  loadout is back) or stopped. A scheduled switch that was refused is listed too.
  Before, a switch or Stop by hand left no trace there.
- After a switch the loadout's services are watched until they are healthy. One more
  Activity line says after how long, or which service keeps restarting, has exited
  or is still not healthy after 40 minutes. Until then `GET /status` has `health`
  and the Dashboard says so under the loadout's name. `last_error`, the metrics and
  the alerts are as before; the help text of `loadout_scheduled_switches_total` now
  says that a success means the containers were started.
