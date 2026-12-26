- The Whisper health probe no longer counts a text or object in place of the
  model list as loaded models. An `/api/ps` answer of the wrong shape is
  logged and counts as undecided; a failure already known stays reported.
