- Services: when Docker goes away during the check 2 seconds after a start, the
  start answers the same 503 as the service list ("Docker cannot be queried"),
  not a general 500; Docker's text, which can name its socket, goes to the
  loadout-manager log only.
