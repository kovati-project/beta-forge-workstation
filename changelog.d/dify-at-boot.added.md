- `DIFY_AT_BOOT=true` in `docker/.env` makes `start-all.sh`, and so the boot unit,
  start Dify too; until now Dify stayed stopped after a reboot. It is off unless set.
  Before turning it on, deploy Dify once by hand or pull its images: the setting also
  creates a Dify that was never deployed.
  Dify starts last and the step is time-limited (300 s by default, less when most of
  the unit's 600 s are used up). If Dify fails or has not started by then, the services
  still waiting stay stopped, and the run says what to do and ends with an error. Its
  database is never recreated.
  With the setting on, `update.sh` also starts a stopped Dify service it applies, and
  `healthcheck.sh` fails when Dify's API, web, worker, beat, plugin daemon, SSRF proxy
  or database is down.
