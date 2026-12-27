- Admin > Users: when Authentik does not answer a save, delete, promote or demote,
  or answers it with a server error, the message no longer says that Authentik is
  unreachable or that the change failed. It says that it is not known whether the
  change was made, or that it may be partial, and the list is read again.
- Storage: the size of a directory counts each file once, so the Hugging Face
  cache no longer shows at twice its size. A MinIO that hangs now shows as
  unavailable after half a minute instead of holding the page, and the buckets
  after one that did not answer are reported as not listed.
- Operations > Runbook: it names the pages and buttons as they are in the UI, and
  its curl commands send an API key from `LOADOUT_API_KEY`, so they also work
  with sign-in required.
- `deploy-phase10.sh`: a service that runs but does not answer, Grafana for
  example, is now listed under "Failed services" at the end, with its log.
- Custom loadouts: a service whose GPU reservation gives no `count` or
  `device_ids`, or `count: -1` or a count in quotes, is no longer taken to use no
  GPU. A service that reserves only a number of GPUs makes its loadout
  incompatible with every other GPU loadout, since the compose file does not say
  which ones it gets. This matters only if you edited a compose file by hand.
- Custom loadouts: a saved one with such a service can now be invalid, and is
  then missing from the Loadout page. The page does not say so:
  `GET /loadouts/catalog` (under `skipped`) and the loadout-manager log name it
  and why. In `/data/loadout-manager/custom-profiles.yaml` add
  `vram_required_gb` to it, and if it has `exclusive_gpus`, list every GPU the
  reason names or remove that line. Or name the GPUs with `device_ids` in the
  compose file.
