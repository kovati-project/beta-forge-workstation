- Loadout assistant: an `assistant.json` written by a newer version is no longer
  rewritten as the current version without the settings this one does not know.
  It is left as it is, and every assistant request answers 409 saying how to proceed.
- Loadout assistant: a saved setting with a value of the wrong type (`base_url: 7`,
  `runs_on: [1]`, `timeout_s: NaN`) no longer gives a bare 500. The config is shown
  with the setting listed under `problems` (by name, never its value) and its default
  in its place, the settings form says so, and a save of that setting repairs it.
  Until then the config is not used for chat or Test, so its key is not sent to the
  default server.
