- Settings > Configuration: saving `LOADOUT_ALLOWED_HOSTS` or `LOADOUT_ALLOWED_ORIGINS`
  now checks that this page stays reachable before saving.
- An entry of `LOADOUT_ALLOWED_ORIGINS` that is no address, such as `http://[x`, is now
  passed over.
- Settings > Configuration on a narrow screen: the settings are stacked, so long values
  and the Save and Cancel buttons stay on the page.
