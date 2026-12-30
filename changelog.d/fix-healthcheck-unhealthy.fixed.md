- `scripts/healthcheck.sh`: every running container with a Docker healthcheck that
  reports "unhealthy" is now a failure, named with a hint (`docker logs --tail 50
  <name>`), so a hung MCP server no longer passes because its container runs. A
  healthcheck that is still "starting" is a neutral line, and a container without one
  is checked as before. The OpenHands overseer keeps its own check and is not counted
  twice. The script still restarts nothing.
