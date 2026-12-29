- `install-backup-timer.sh`: a second run without `BACKUP_ONCALENDAR` or
  `BACKUP_MODE` keeps the installed time and mode and says so. It used to put them
  back to 03:30 and `all` without a word, also when `setup-systemd-service.sh` ran it.
  If the installed value cannot be read, it stops and asks for the setting.
- `setup-systemd-service.sh` installs the backup timer first, so nothing else has been
  written if that stops.
