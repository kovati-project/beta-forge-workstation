- Saving a custom loadout, creating or revoking an API key (Expose and Admin) and deleting a
  vector collection no longer wait for ever for a server that does not answer. After 60 seconds
  (120 for a vector collection) the UI says that it is not known whether the change was made,
  unlocks the form or dialog with your input kept, and reads the list again (from a dialog,
  when you close it). Nothing is sent a second time. If a later try finds the name taken, it
  says that the unanswered one may have created it.
- If a list cannot be read again after a change that got no answer, the old rows stay with a
  note that they may be out of date (API keys and vector collections). For this the Expose key
  list gives up after 15 seconds, and the collection list, only after such a delete, after 60.
