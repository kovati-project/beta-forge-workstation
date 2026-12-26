- A loadout whose vLLM model slot (`current`, `current-b`, `large`) leads to no
  model the vLLM container can load is reported before it starts: in the switch dialog
  of the Loadout page and of the setup wizard, and as `model_warnings` in
  `GET /loadouts`. The answer of `POST /activate/{name}`, the log and the Activity feed
  say it too, for a switch by schedule, assistant or API. The switch still goes on.
  Before, it stopped the running loadout and reported success, and vLLM then failed.
