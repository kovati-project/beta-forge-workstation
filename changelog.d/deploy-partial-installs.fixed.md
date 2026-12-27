- `deploy-phase02.sh` no longer keeps a half-downloaded NVIDIA keyring that made every later run
  fail. The CUDA keyring package is a download into a private temporary folder, and the container
  toolkit keyring is replaced only by a complete one.
- `deploy-phase04.sh` no longer ends with "Deploy complete" when ComfyUI-Manager failed to
  install: it warns and ends with "completed with warnings". A clone whose requirements did not
  install is removed, so the next run tries again.
