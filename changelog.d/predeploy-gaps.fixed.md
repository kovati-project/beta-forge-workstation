- `scripts/predeploy-check.sh` now exits 1 when the password of a database role that a service
  uses could not be tested, for example while the database is still starting: the line says
  `NOT-CHECKED`. It used to say `unknown` and exit 0. A database that is stopped or not there,
  and a service in `DISABLED_SERVICES`, do not count.
- It no longer calls a container `unchanged` when `up` from this checkout would replace it: one
  made from another folder is `RECREATE`, and one whose image differs from the one its
  reference names on the host is `IMAGE`. For a vLLM container both exit 1.
