- Saving a loadout assistant config that holds an unpaired surrogate is refused
  with a 422 that names the setting. Before, such a value in `model` was saved and
  the settings could not be read again. A config saved that way can now be read
  and corrected: the bad characters are shown as U+FFFD, and a stored API key
  that holds one is ignored, so enter the key again. The file keeps the stored
  values until they are changed. A bad API key leaves it only when you save a
  new key for that config, clear its key (`"api_key": ""`) or delete the config.
  A bad text setting is replaced when you change that setting or the config's
  provider, or delete the config. Saving anything else leaves both as they are.
- A loadout assistant chat or Test no longer answers 500 when an Anthropic or
  Bedrock reply has text that is not a string, or a Bedrock reply has an `output`
  or message that is not an object. It gets a 502 that says so (Test reports the
  error). Such text is left out of a turn that also calls tools.
