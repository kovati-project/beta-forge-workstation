- Secret rotation no longer treats a database container it could not inspect (a timeout, a Docker
  daemon that does not answer, permission denied) as one that does not exist. That skipped its
  password change while `docker/.env` got the new value. Only Docker's `No such container` answer
  counts as absent now; otherwise the secret is not rotated and nothing is changed for it.
