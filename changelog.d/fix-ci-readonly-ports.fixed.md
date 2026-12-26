- CI: the job `read-only services (real images)` no longer publishes host ports,
  so something already listening on the runner (port 443 was taken) cannot fail
  it. The test talks to each container on its own address.
