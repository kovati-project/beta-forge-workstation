- Deploy scripts: a container of another compose project that has a named volume the
  new container would not use is no longer removed, running or not. The script stops
  and names the volumes; the new service would have started without the data in them.
  `REMOVE_ORPHAN_NEW_VOLUMES=1` goes ahead (the old volumes are kept). It also stops
  when it cannot read the container's volumes. `predeploy-check.sh` says which volumes
  are concerned.
