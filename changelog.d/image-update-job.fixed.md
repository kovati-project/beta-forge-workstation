- Closing or reloading the page no longer ends an image update (**Update Images**)
  after the service it was applying. The update now runs on the server to its end.
  A page opened while it runs, also in another tab, shows its progress, and one
  opened later shows the last result. A second update is refused while one runs.
  A restart of loadout-manager still ends it, and its result is then lost.
