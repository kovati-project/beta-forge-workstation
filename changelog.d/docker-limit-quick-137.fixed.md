- The health check and the pre-deploy check could say that Docker does not answer when a command in
  a container ended with status 124 or 137 in the last second before the time limit (with
  `DOCKER_CALL_TIMEOUT=1`, even a quick command).
