- A loadout card shows what the loadout needs and how much GPU memory is free,
  without a tick or a cross. The red cross also stood on loadouts that could be
  started, on an idle host too.
- The last check of the setup wizard can pass on a host that has opted out of a
  service (`DISABLED_SERVICES` in `docker/.env`). One that is not running is
  listed as opted out and not counted. One that runs anyway is still checked.
- Operations → Services offers Restart for a service that has stopped or keeps
  restarting. Where Restart is off, the card says why, also for opted-out
  services, which used to be refused only after the click.
