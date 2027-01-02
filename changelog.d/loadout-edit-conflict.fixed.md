- Loadout: saving a custom loadout that was changed after the Edit form was opened (in another
  tab or browser, by the loadout assistant, a script or a hand edit) is now refused instead of
  silently undoing that change. The form keeps what you typed and offers to load the current
  version. Scripts that send no `version` with `PUT /loadouts/{name}` save as before.
