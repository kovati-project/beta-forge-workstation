- While the alert history cannot be saved, an alert whose description carries a
  value that changes (`{{ $value }}`: GPU temperature, free VRAM, disk, memory
  and others) is now passed on to the off-box channels about once an hour, like
  any other, instead of at every Alertmanager re-send (5 minutes). The same
  notification is now the same alerts (labels), status and start; different
  alerts, and a resolve, are still passed on at once, with their text unchanged.
