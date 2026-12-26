- The operations health and diagnostics answers, the reasons on the Network
  page (Caddy, its routes, WireGuard, interfaces) and the GPU telemetry error
  (`/status`, `/health`, `/api/metrics/gpu`, a refused activation) now use fixed
  text and point to the loadout-manager log, which has the detail. They still say
  which step failed and how, for example that Docker timed out or refused
  permission, that a command ended with an exit code, or that the NVIDIA driver
  is not loaded.
- The last error of a failed switch points to the log once.
