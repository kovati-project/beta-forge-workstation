- Admin > Users: when Authentik does not answer a save, delete, promote or demote
  in time, the message no longer says it is unreachable. It says that it is not
  known whether the change was made, and the list is read again.
- Storage: the size of a directory counts each file once, so the Hugging Face
  cache no longer shows at twice its size. A MinIO that hangs now shows as
  unavailable after a few seconds instead of holding the page.
- Operations > Runbook: it names the pages and buttons as they are in the UI, and
  its curl commands send an API key from `LOADOUT_API_KEY`, so they also work
  with sign-in required.
- `deploy-phase10.sh`: a service that runs but does not answer, Grafana for
  example, is now listed under "Failed services" at the end, with its log.
- Custom loadouts: a service whose GPU reservation gives no `count` or
  `device_ids`, or `count: -1` or a count in quotes, is no longer taken to use no
  GPU. A service that reserves only a number of GPUs makes its loadout
  incompatible with every other GPU loadout, since the compose file does not say
  which ones it gets.
