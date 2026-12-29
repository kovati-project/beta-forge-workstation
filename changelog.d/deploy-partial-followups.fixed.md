- `deploy-phase04.sh` no longer calls a half-finished ComfyUI-Manager "already installed". While
  ComfyUI runs, it finishes an interrupted clone and installs the Python packages again when they
  are missing (a re-created ComfyUI container loses them). An unfinished folder is kept, renamed to
  `ComfyUI-Manager.incomplete-<time>.disabled`. A complete install needs no network, and ComfyUI is
  not restarted. `validate-phase04.sh` judges the Manager the same way.
- The final summary of `deploy-all.sh` now repeats many of the warnings that phases 03-06 and 09-13
  print when they carry on from a failed step or leave something for you to do, and then no longer
  says "All phases completed successfully". It does not repeat every warning (not, for example, why
  phase 07 left JupyterLab stopped), so read the phases' output too.
- `deploy-phase02.sh` no longer leaves the NVIDIA Container Toolkit package list empty or cut off
  when it is interrupted or the download fails.
