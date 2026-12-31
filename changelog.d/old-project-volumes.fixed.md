- Deploy scripts: a container of another compose project that has a named volume the
  new container would not use is no longer removed, running or not. The script stops
  and names the volumes and the steps to back them up and restore them; the new service
  would have started without the data in them. `REMOVE_ORPHAN_NEW_VOLUMES=1` goes ahead
  (the old volumes are kept). It also stops when it cannot read the container's volumes.
  Caddy's `caddy-config` volume (autosave only) does not stop it. Phases 08, 09 and 10
  look at all their containers before they remove one.
  The steps stop what still writes before the backup. `predeploy-check.sh` says which
  volumes are concerned.
