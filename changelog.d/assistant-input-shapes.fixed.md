- A loadout assistant chat no longer fails when a message from the client holds
  an unpaired surrogate; it is replaced with U+FFFD before it reaches the model
  server.
- A loadout assistant chat no longer answers 500 when an OpenAI-compatible
  server sends a reply of the wrong shape. A message that is not an object,
  `tool_calls` that are not a list, or an answer whose content is not text gets
  a 502 that says so. A tool call that is not an object, or has no `function`
  object or string name, gets a tool error for that call only. Content that is
  not text is left out of a turn that also calls tools.
