- A stack update or rollback while Docker does not answer no longer waits
  180 s for each of its own `docker inspect` reads (the image a service runs,
  the container id, its labels, its healthcheck, how it stands after a
  rollback, the databases it only reports on): they get 60 s too. An update
  now stops asking Docker after the first read that goes unanswered, as a
  settings save does: the services after it are listed as not applied and the
  databases as not checked, and the update ends with errors, never "Update
  complete". A service held back because Docker did not answer about the
  database it needs now says so, instead of "not running and healthy". A
  rollback that cannot get an answer before it changes anything answers 503
  and changes nothing; after the recreate it says "NOT verified" or "not
  confirmed", never that the service is fine or broken.
