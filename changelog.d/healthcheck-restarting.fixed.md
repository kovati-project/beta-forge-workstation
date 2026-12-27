- `healthcheck.sh` counted a container that Docker is about to restart after a crash as running, if
  it has no port to ask: the Authentik worker and Redis, Dify's workers, the GPU metrics exporter
  and the MCP servers. It now fails the check, says so and names the log to read. A container that
  stays up for a while between crashes can still pass.
