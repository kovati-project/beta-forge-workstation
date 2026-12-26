- Secret rotation no longer reports "nothing was changed" when changing a database password timed
  out or failed in another way that does not say whether it took effect (a lost connection, a killed
  process). The old password is now set again on that role too, and the response says the outcome is
  uncertain for it. Failures that show nothing was changed are reported as before.
