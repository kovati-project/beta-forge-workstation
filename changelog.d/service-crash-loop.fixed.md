- A service that crashes and keeps being restarted is no longer reported as starting or running.
  `/api/services` gives it the status `crash_loop` (after 3 restarts), and Tools, the Dashboard and Expose show it in red with the restart count.
  Its switch is on, so it can be stopped, as is the switch of a service that is restarting.
  Starting a service that exits or crashes within 2 s now fails with the end of its log, also when Compose has just created it.
