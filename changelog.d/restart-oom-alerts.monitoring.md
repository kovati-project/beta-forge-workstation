- New alerts for containers that keep restarting (`ContainerRestartLoop`: 3 restarts
  in an hour) or run out of memory (`ContainerOOMKilled`, `HostOOMKill`), and
  `ContainerStateNoData` when the data for them is missing. loadout-manager exports
  Docker's restart count and `oom` events of every container. `scripts/update.sh`
  applies both halves.
