- The loadout manager no longer takes a folder it cannot list for an empty one when it
  looks for an unfinished write of `docker/.env`. After a disk error, or with too many
  files open, it went on as if there were none; now nothing is written or started, and
  the answer says that `docker/.env` cannot be read.
  "Rotate all" still lists what it had rotated when that happens halfway.
