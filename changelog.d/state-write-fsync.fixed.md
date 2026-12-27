- API keys, assistant configs, custom loadouts, the alert history, the switch
  schedule and the other state files are now written to disk before they replace
  the old file, so a power cut just after a save no longer leaves them empty.
- An empty API key, assistant config, custom loadouts, alert history, state or
  schedule file is now named in the loadout-manager log. It is still read as
  holding nothing.
