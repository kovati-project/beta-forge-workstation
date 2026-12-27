- Custom loadouts: saving one in the Loadout editor no longer removes the
  `incompatible_with` entries you added to `custom-profiles.yaml` by hand. A save
  through the API or the assistant that leaves the field out keeps them too, and
  `[]` removes them. The editor has no field for them: to take one out, edit
  `/data/loadout-manager/custom-profiles.yaml`. Entries that an earlier save
  removed do not come back; add them again. Comments in that file are still lost
  on every save.
