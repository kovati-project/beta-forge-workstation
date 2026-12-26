- A loadout assistant chat no longer fails when a message from the client holds
  an unpaired surrogate; it is replaced with U+FFFD before it reaches the model
  server.
- A loadout assistant chat no longer answers 500 when an OpenAI-compatible
  server sends a reply of the wrong shape. A message that is not an object,
  `tool_calls` that are not a list, or an answer whose content is not text gets
  a 502 that says so. A tool call that is not an object, or has no `function`
  object or a non-empty string name, gets a tool error for that call only.
  Content that is not text is left out of a turn that also calls tools, and NaN
  or an infinite number beside a call's arguments gets a 502.
- Every tool call the loadout assistant sends back to a model server now has an
  ID, the type `function` and a tool name. A call that came without a usable ID
  gets one that no other step of the chat uses.
