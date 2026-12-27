- `setup-storage-phase07.sh` and `setup-phase08.sh` give the `/data` directories to the
  user behind `sudo`, as `setup-storage.sh` does. Run with sudo, they gave datasets,
  models, checkpoints and the n8n notes to root.
- The n8n notes that `setup-phase08.sh` writes name the stable model `kovati-chat` instead
  of one fixed model, and say where the Loadout Manager API key comes from.
- `update-system.sh check` and `healthcheck.sh` show colours instead of printing their codes.
