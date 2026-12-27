- Grafana (3001), Label Studio (8081), JupyterLab (8888) and the MinIO console (9001)
  answer on the workstation itself only (#68). From another machine, use
  `https://ai.local/grafana/`, `/label-studio/`, `/jupyter/` and `/minio/`, behind the
  Authentik sign-in. MinIO's S3 API stays on port 9000.
