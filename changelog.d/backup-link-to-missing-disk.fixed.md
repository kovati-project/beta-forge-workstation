- `scripts/backup.sh`: a service folder, datasets folder or `docker/.env` that is a symlink to a disk that is not there, or lies
  below such a link, is now a failed part, so no old backup is removed. Before, it counted as "not present"
  and the run passed. This also shows for a backup started from the UI when the link leads outside `/data`,
  which that backup cannot see: run the script on the host then. The message for a backup that gives no sign
  of life no longer blames only Docker. A link straight to an empty mount point is still not noticed: link to a
  folder on the disk instead.
