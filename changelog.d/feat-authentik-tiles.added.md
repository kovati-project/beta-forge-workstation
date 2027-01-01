- The Authentik page (*My applications*) has a tile for the Dashboard and for each app.
  Prometheus and MinIO show to administrators only, and apps in `DISABLED_SERVICES` have
  no tile after `bash scripts/authentik-tiles.sh`; run it once after updating, and after
  changing that line. The tile of the forward auth application (such as "AI
  Workstation"), which only led to Open WebUI, is hidden; sign-in is unchanged (#1149).
