- A restart, crash or power cut in the middle of a loadout switch or a Stop no
  longer leaves a wrong record. Before, the old loadout could be shown as active
  while nothing ran, a half-started one as nothing or as another loadout, and after
  a full disk two loadouts could end up on the same GPUs. At its start the Loadout
  Manager now records what Docker runs; it starts, stops and removes nothing. It
  says which switch was interrupted (`last_error`, the Activity feed,
  `switch_interrupted` in `/status`), and the new `SwitchInterrupted` alert stays
  until the next successful switch or a Stop. While it checks, for up to 2 minutes,
  activating is refused. `start-all.sh` waits for the check and says when the
  loadout it finds running is incomplete. As before, a boot after a restart that
  came while the old loadout was being taken down starts that loadout again.
