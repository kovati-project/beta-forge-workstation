- `DIFY_AT_BOOT=true` in `docker/.env` makes `start-all.sh`, and so the boot unit,
  start Dify too; until now Dify stayed stopped after a reboot. It is off unless set.
  Dify starts after the other stacks, its database is never recreated, and a Dify
  that fails does not stop the rest of the boot (the run still ends with an error).
  With the setting on, `update.sh` also starts a stopped Dify service it applies, and
  `healthcheck.sh` fails while Dify is down.
