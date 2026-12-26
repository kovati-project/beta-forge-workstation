- The two alert rules that were only comments in `alerts.yml`, `PrometheusStorageHigh`
  and `TrainingCheckpointError`, are removed. Prometheus keeps 90 days with no size
  limit, so there was no limit to compare its storage with, and `FilesystemCritical`
  already watches the disk it is on. Nothing here reports failed training
  checkpoints, so no rule could see them. The active rules are unchanged.
