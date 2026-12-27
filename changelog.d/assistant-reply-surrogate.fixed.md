- A loadout assistant chat no longer fails when a model server's reply holds an
  unpaired surrogate in its text, a tool name, a tool call ID, a model ID or an
  error message. Each is replaced with U+FFFD, and the other tool calls of the
  turn still run.
