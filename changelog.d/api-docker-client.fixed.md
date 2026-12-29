- Loadout Manager: when Docker does not answer as the API starts, service
  control, the image list and stack updates now come back with Docker, without a
  restart of loadout-manager. A hung Docker daemon is reported after about 10
  seconds, not a minute, and no longer delays the API's start by two minutes.
