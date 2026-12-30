- Long actions that get no answer no longer show only their busy text for ever.
  After 30 seconds without an answer they say "No answer yet; the server may
  still be working on it", keep the button busy and are not given up on any
  earlier than before; an answer that comes later is shown as usual. This covers
  activating a loadout (Loadout page and setup wizard), Stop all, rotating one
  or all secrets, updating the images (Settings and Operations), running a
  backup, starting a model download, the assistant's chat and Confirm, a
  configuration value that recreates services, and the setup wizard's image
  pull and checks (until their first line).
- Expose: starting or stopping an MCP server says "Starting…" or "Stopping…" on
  its card while it runs; before, only screen readers were told.
- An answer cut off in its body (the server said yes, then the connection
  dropped) reads "Not confirmed" instead of failed.
- Setup wizard, network step: after a save with no answer, the box keeps the
  user's choice, also one clicked while the saved choice is read again, and
  says what is saved when that differs. Continue sends the user's choice.
- A configuration value whose entry does not say which services it recreates
  is no longer given up on after 60 seconds.
