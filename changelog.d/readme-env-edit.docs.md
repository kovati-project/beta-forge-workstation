- `README.md`, "Changing the workstation host": the command for `docker/.env` keeps a copy, adds the
  line at the end instead of using `sed -i`, and also works when the file had no `WORKSTATION_HOST`
  line. `sed -i` replaces the file, which breaks the Loadout Manager's mount of that one file.
