- `healthcheck.sh` counted a container that crashes and is restarted again and again as running, if
  it has no port to ask: the Authentik worker and Redis, Dify's workers, the GPU metrics exporter
  and the MCP servers. It now fails the check, says so and names the log to read.
