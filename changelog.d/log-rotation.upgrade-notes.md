- **Container logs may have no size limit on an existing host.** Run
  `bash scripts/validate-phase13.sh`: it warns when `/etc/docker/daemon.json` sets
  no `max-size`, and names the containers without a limit. To fix it, add
  `"log-driver": "json-file"` and `"log-opts": {"max-size": "100m", "max-file": "3"}`
  to that file and restart Docker, which interrupts the containers. Then create
  the containers again (`docker compose ... up -d --force-recreate`): a container
  keeps the log settings it was created with.
