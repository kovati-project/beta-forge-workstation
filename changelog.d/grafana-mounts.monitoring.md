- Grafana mounts its provisioning folder read-only: it only reads the data source and
  dashboard files, which belong to the git checkout. Prometheus has a `start_period` of 60
  seconds, so failed health checks during a slow start don't make it unhealthy, which would
  keep Grafana from starting. The next deploy recreates both containers; their data stays.
