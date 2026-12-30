- Short actions no longer keep their button busy for ever when the server never
  answers. After 60 seconds the button is free again, the page says it is not
  known whether the action was done (never that it failed), and it reads the
  state again where that is cheap. This covers creating, changing, deleting,
  promoting and demoting a user; saving, testing, deleting and switching an
  assistant config, and confirming what the assistant proposed; deleting a
  loadout; changing a configuration value that recreates no service; registering
  a model; the alert channel and MCP server tests; and the setup wizard's
  secrets, network and finishing steps, and re-opening the wizard. A Bedrock
  assistant test has its timeout and 15 seconds. Saving an assistant config now
  says "Saving…" while it runs.
- Finishing the setup wizard with no answer reads the setup status again, and
  goes on when it says setup is complete.
- An error thrown by the page's own code is no longer taken for a lost
  connection: only fetch's own failure is "not confirmed".
