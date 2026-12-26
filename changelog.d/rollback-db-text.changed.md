- When `docker start` brought an old database container back after a failed recreate, the
  message now says that the container "has not been recreated yet". It said "the update is
  still not applied", also after a password rotation. The message that refuses a database
  rollback now also says what to run if the recreate failed and the container is gone.
