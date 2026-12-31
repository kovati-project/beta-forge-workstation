- While the API key file cannot be read, a request that sends an API key is told that keys
  cannot be checked right now (503), instead of being asked for a key.
- When the API key file cannot be written, creating or revoking a key says so, and that
  nothing was changed, instead of "Internal server error".
- API Keys pages: a create or revoke that fails is said where the button was pressed.
- `validate-phase06.sh` and the scripts that wait for the Loadout Manager say when it
  cannot check access (503).
