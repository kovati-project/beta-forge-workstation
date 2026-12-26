- New alerts for containers that keep restarting (`ContainerRestartLoop`: 3 restarts
  in an hour) or run out of memory (`ContainerOOMKilled`, `HostOOMKill`), and
  `ContainerStateNoData` when the data for them is missing. loadout-manager exports
  Docker's restart count and OOM flag of every container. Recreate loadout-manager and
  Prometheus to get them.
