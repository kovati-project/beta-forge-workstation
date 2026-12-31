- After the machine's clock had been ahead and was set right, a missed scheduled
  switch was not reported until the clock reached the time it had shown (up to two
  days). Missed runs are reported from the corrected time now, and a "missed" note
  on an entry for a time that is still to come is removed. A switch that already
  ran, too early, for its next time is still not run again at that time; the
  Activity feed now says so beforehand, so you can delete the entry and add it
  again. A clock that is behind looks the same: a "missed" note for a time it has
  not reached is removed, and once the clock is right the run is reported again,
  unless the switch has run later than that or the clock was more than a year
  behind. A clock that was never set (a date before 2026) removes nothing.
