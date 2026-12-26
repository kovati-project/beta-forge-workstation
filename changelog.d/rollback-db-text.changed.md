- The messages about recreating a database container by hand are clearer: starting the old
  container again means that it "has not been recreated yet", not that a password rotation
  failed. The rollback message now also says what to run if the container is already gone.
