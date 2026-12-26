- The services that do not run GPU work now have a memory limit, set per container with
  `<CONTAINER_NAME>_MEM_LIMIT` in `docker/.env` (defaults and reasons in
  `docker/.env.example`). Postgres, Qdrant, MinIO, Authentik's Postgres and Dify's database
  have the variable but no limit by default. GPU services are not limited.
