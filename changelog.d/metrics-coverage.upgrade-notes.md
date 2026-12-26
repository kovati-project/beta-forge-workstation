- On a host that runs Caddy, re-run `sudo bash scripts/deploy-phase13.sh` to install the new
  Caddyfile: Prometheus is recreated with a `caddy` job, which is DOWN (and `ServiceDown`
  fires) until Caddy has the metrics listener. For MinIO metrics, create the token as in
  [docs/runbooks/metrics.md](docs/runbooks/metrics.md).
