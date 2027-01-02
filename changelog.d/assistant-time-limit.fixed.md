- Loadout assistant: a model that sends its answer bit by bit can no longer keep a message
  going without end. `timeout_s` is now the limit for one whole answer, and a message has
  three times that for all its steps (6 minutes by default, 15 at most).
