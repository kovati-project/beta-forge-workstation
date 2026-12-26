- A compose file, `profiles.yaml` or custom loadouts file that cannot be parsed
  no longer has parts of its content copied into the loadout-manager log or into
  `GET /loadouts/catalog`. Only the kind of error, the file name and the line
  and column are reported.
