- **Container logs may have no size limit on an existing host.** Run
  `bash scripts/validate-phase13.sh`: it warns when `/etc/docker/daemon.json` sets
  no `max-size`, and names the containers without a limit. To fix it:
  1. Save a copy of the file. Set `"log-driver": "json-file"` in it, and
     `"max-size": "100m"` and `"max-file": "3"` in `"log-opts"`; keep what else is there.
  2. Check it with `sudo dockerd --validate --config-file=/etc/docker/daemon.json`:
     Docker does not start with a broken file.
  3. Restart Docker (`sudo systemctl restart docker`), which interrupts the containers.
  4. Create the named containers again, service by service
     (`docker compose ... up -d --force-recreate <service>`): a container keeps the log
     settings it was created with. Without a service name, that command also starts
     services you had stopped.
