- A secret rotation or settings save while Docker does not answer about a
  database now waits for it once, not once for each service that needs it:
  after the first unanswered `docker inspect`, the services after it are
  listed as not recreated, with the commands to recreate them, as after an
  unanswered `docker compose ps`.
- A stack update that cannot tell whether it changed a service's image no
  longer removes the service's rollback record. It keeps the image the
  service ran before, marked as not confirmed, and the note names it. A
  rollback first checks which image the service runs: it goes back to that
  image only if the service runs another one now, otherwise to the image
  recorded before that update. When there is none, or Docker cannot say,
  nothing is changed and the answer says why.
