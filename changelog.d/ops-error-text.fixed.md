- The operations health and diagnostics answers, the Caddy reason on the Network
  page and the GPU telemetry error (`/status`, `/health`, `/api/metrics/gpu`, a
  refused activation) now use fixed text and point to the loadout-manager log,
  which has the detail. They still say which step failed and how, for example
  that Docker timed out or refused permission, or that the NVIDIA driver is not
  loaded.
