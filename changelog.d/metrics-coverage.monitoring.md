- Prometheus now scrapes Qdrant, Caddy and, once `MINIO_PROMETHEUS_TOKEN` is set, MinIO
  ([docs/runbooks/metrics.md](docs/runbooks/metrics.md)). Caddy serves its metrics on an
  unpublished `:2021`; the admin API is unchanged. PostgreSQL has no metrics endpoint and is
  still not collected.
