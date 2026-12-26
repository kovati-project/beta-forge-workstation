- Saving a loadout assistant config that holds an unpaired surrogate is refused
  with a 422 that names the setting. Before, such a value in `model` was saved and
  the settings could not be read again. A config saved that way can now be read
  and corrected: the bad characters are shown as U+FFFD, and a stored API key
  that holds one is ignored, so enter the key again.
- A loadout assistant chat or Test no longer answers 500 when an Anthropic or
  Bedrock reply has text that is not a string, or a Bedrock reply has an `output`
  or message that is not an object. It gets a 502 that says so (Test reports the
  error). Such text is left out of a turn that also calls tools.
