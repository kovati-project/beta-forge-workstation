- `deploy-phase02.sh` no longer keeps a half-downloaded NVIDIA keyring that made every later run
  fail. Both keyrings are downloaded to a temporary file and moved into place only when complete,
  and a partial file left by an earlier run is downloaded again.
- `deploy-phase04.sh` no longer ends with "Deploy complete" when ComfyUI-Manager failed to
  install: it warns and ends with "completed with warnings". A clone whose requirements did not
  install is removed, so the next run tries again.
