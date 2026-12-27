- A long loadout assistant chat no longer starts with a reply when it is cut to
  its last 40 messages, which Amazon Bedrock refused on every later message.
- A new message over 8000 characters is no longer cut without a word: the
  assistant says the limit while you type and does not send it.
- With an OpenAI-compatible server, a tool call cut off at the token limit now
  says so instead of going back to the model as invalid arguments, and a reply
  cut off while the model was still reasoning is explained instead of shown raw
  or left empty.
- When AWS credentials cannot be loaded (an expired login, for example), the
  assistant's answer is now fixed text; the reason is in the loadout-manager
  log.
- The assistant panel has a **Retry** button when its configuration could not be
  read, a new config says **Saved**, and **Confirm** and **Dismiss** no longer
  drop the keyboard focus to the top of the page.
- After a send that failed, the loadout assistant joins your messages into one
  turn, so a provider that needs the roles to alternate accepts the next one.
- When the model server fails after the assistant has already created or changed
  a loadout, the error now says which, and the Loadouts page shows it.
