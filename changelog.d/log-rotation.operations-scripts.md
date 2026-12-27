- `deploy-phase02.sh` adds the container log limit (100 MB, 3 files) to an
  existing `/etc/docker/daemon.json`. Before, it skipped a file that had a
  `default-runtime`, and replaced any other one, which lost the owner's settings.
  Now it adds only missing keys, keeps the previous version, stops when the file
  is not valid JSON, and puts the old file back when Docker does not start.
- `validate-phase13.sh` and `security-hardening-audit.sh` check for a log size
  limit, no longer only for a log driver, and name the containers without one.
