- The Loadout Manager API limits the length of text it saves or passes on
  (settings written to `docker/.env`, assistant backend URL and region, custom
  loadout lists, model names and paths, Authentik user fields, alert routing,
  text to speak, search and path query strings). An oversized value gets a 4xx
  naming the field instead of being stored or forwarded; a model name too long
  for the file system is no longer a 500. Long strings in an Alertmanager
  notification are cut to 8192 characters, so the alert is still recorded. The
  limits are in `loadout-manager/api/limits.py`.
