- A GPU service can no longer be started or stopped from the Tools page while a
  secret rotation runs: the request is refused (409, busy) like a loadout switch.
  The refusal now names its reason, a loadout switch or stop or a secret
  rotation, instead of always saying "Profile switch in progress".
