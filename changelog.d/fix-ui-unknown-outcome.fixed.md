- An action whose request got no answer (the connection broke, it was aborted, or
  the proxy answered for the API) no longer says it failed with the browser's own
  words ("Failed to fetch"). It says the action may or may not have been done, and
  the page reads the state again where that is cheap. This covers stop all,
  activating a loadout, starting, stopping and restarting a service, rollback, the
  deletes and the other actions. An error the API answered with still shows its
  reason.
- "Run backup" with no answer says the backup may not have started, instead of
  pointing to a run that does not exist.
- The Loadout page no longer puts a second period after a reason that has one.
