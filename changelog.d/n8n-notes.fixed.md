- The n8n notes that `scripts/setup-phase08.sh` writes no longer name things n8n can't
  use: Dify's database (it is on a network of its own; the notes give the shared
  PostgreSQL instead), folders outside `/files`, a "Docker Run" node and a separate
  upscaler. Run the script again to replace the notes on a host that has them.
