- The Loadout Manager API limits the length of text it saves or passes on
  (settings written to `docker/.env`, assistant backend URL and region, custom
  loadout lists, model names and paths, Authentik user fields, alert routing,
  text to speak, search and path query strings). An oversized value gets a 4xx
  naming the field instead of being stored or forwarded; a model name too long
  for the file system is no longer a 500. An Alertmanager notification is cut
  rather than refused: strings (label names too) to 8192 characters, a labels or
  annotations map to 256 entries (the ones that are read are kept) and the
  alerts to 1000. The limits are in `loadout-manager/api/limits.py`.
