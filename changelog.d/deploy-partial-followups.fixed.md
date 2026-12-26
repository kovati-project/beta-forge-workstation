- `deploy-phase04.sh` no longer calls a half-finished ComfyUI-Manager "already installed". While
  ComfyUI runs, it finishes an interrupted clone and installs the Python packages again when they
  are missing (a re-created ComfyUI container loses them). An unfinished folder is kept, renamed to
  `ComfyUI-Manager.incomplete-<time>.disabled`. A complete install needs no network, and ComfyUI is
  not restarted.
- `deploy-all.sh` no longer says "All phases completed successfully" when a phase ended with
  warnings: the final summary lists them (phases 04, 06 and 13).
- `deploy-phase02.sh` no longer leaves the NVIDIA Container Toolkit package list empty or cut off
  when it is interrupted or the download fails.
