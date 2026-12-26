- Saving a custom loadout, creating or revoking an API key on the Expose page and deleting a
  vector collection no longer wait for ever for a server that does not answer. After 60 seconds
  (120 for a vector collection) the UI says that it is not known whether the change was made,
  the dialog can be closed again with your input kept until then, and closing it reads the list
  again. Nothing is sent a second time.
