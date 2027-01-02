- The LLM address (`http://loadout-manager:8801/v1`, `https://ai.local/v1`): the
  503 for "no loadout is active", "the active loadout serves no chat model" and
  unreadable access settings no longer carries `Retry-After: 30`. openai-python,
  and the tools built on it, waited about a minute (two retries, 30 seconds each)
  before showing these errors, which only a person can resolve. They now carry
  `x-should-retry: false` instead, so the client shows the error at once. A switch
  in progress and a model that is still loading keep `Retry-After: 30`. Right after
  a restart of loadout-manager, while it does not know yet which loadout runs (a
  switch the restart cut off, or a state file not read yet), the answer is the new
  503 `loadout_unknown`, with `Retry-After: 30`. An unreadable state file counts
  for at most 2 minutes after the start, and not once the state has been saved.
