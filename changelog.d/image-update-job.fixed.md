- Closing or reloading the page no longer ends an image update (**Update Images**)
  after the service it was applying. The update now runs on the server to its end,
  and it can no longer be stopped from the page. Loadout switches and stops are
  refused until it ends. A page opened while it runs, also in another tab, shows
  its progress, and one opened later shows the last result. A second update is
  refused while one runs.
- Restarting loadout-manager still ends an image update, and its result is then
  lost. Services already recreated keep the new image, the others the old one, and
  one that was being recreated may be left stopped or missing.
- An image pull that prints nothing for an hour is now stopped and counted as
  failed (`KOVATI_UPDATE_PULL_IDLE_TIMEOUT`).
