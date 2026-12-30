- **The last admin API key can no longer be revoked while sign-in is on.**
  Create another admin key first, then revoke the old one. An Authentik admin
  signed in through `https://ai.local/loadout/` can still revoke it, and make a
  new one there.
- If only read-only keys are left, the bootstrap command
  (`POST /api/keys/bootstrap`, from inside the container) now makes a new admin
  key. Before, it answered that keys already exist, and only editing files on
  the host helped. See `docs/security-api-access.md`.
