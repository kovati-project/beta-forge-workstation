- A stack update or rollback while Docker does not answer no longer waits
  180 s for each read-only question. Asking whether a service runs
  (`docker compose ps`) and the `docker inspect` of the database and health
  checks now get 60 s, the same as a settings save. A Docker that is slow but
  answers within that still gets the whole update or rollback done. When a read
  goes unanswered, the update names the service as not applied, and a rollback
  either changes nothing (when it cannot tell whether Authentik's worker runs,
  instead of rolling the server back alone) or says that it is not verified and
  where the image tag was left. One slow look at what a rollback recreated no
  longer counts it as down.
