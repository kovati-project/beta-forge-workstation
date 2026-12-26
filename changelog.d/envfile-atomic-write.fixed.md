- A loadout-manager stopped while it wrote `docker/.env` (Secrets, Settings, the setup wizard) could
  leave the file cut short or mixed, and nothing noticed. It now keeps a copy of the new content
  until the write is complete, as the host scripts do, so such a write is reported as unfinished by
  the manager and the scripts. The copy goes to the new `docker/env-pending/`, which
  `compose.loadout.yml` mounts read-write (`/compose` stays read-only): **recreate loadout-manager**
  to get it (`update.sh` does); until then it writes without a copy and logs a warning. The file is
  still written in place (it is a single-file bind mount) and is now fsynced; a `docker/.env` the
  manager creates has mode 600. When a write fails and the old content cannot be put back, the copy
  gets the old content, so resolving it cannot bring back a value reported as not saved (a rotated
  password the databases no longer have). Where a finished write left a copy the manager cannot
  delete (a host script's, in the read-only `/compose`), it now refuses to write and says how to
  remove it, instead of writing and leaving that copy to restore the old content.
