- The n8n notes that `scripts/setup-phase08.sh` writes no longer name things n8n can't
  use: Dify's database (it is on a network of its own; the notes give the shared
  PostgreSQL instead), folders outside `/files`, a "Docker Run" node, a separate
  upscaler and image checks by `kovati-chat`. They also say which loadout each example
  needs, that a training loadout needs a stop first, and how to tell that a training
  run has ended. Run the script again to replace the notes on a host that has them.
