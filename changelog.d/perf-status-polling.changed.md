- `GET /api/services` (polled every 10 s) and `GET /api/metrics/containers` (every 15 s
  on the Monitor page) no longer inspect every container on the host. docker-py's
  `containers.list(all=True)` made one Docker API call per container, 61 on a host with
  60 containers; now one list call plus an inspect of only the containers the answer
  needs: running managed services, and a stopped one whose image has not been seen
  (remembered by container ID), or the containers Prometheus reported. The answers
  are unchanged.
