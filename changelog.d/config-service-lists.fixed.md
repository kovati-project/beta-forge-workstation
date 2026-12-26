- Loadout Manager: Unsloth is no longer treated as a batch job. A start from the
  Tools page now reports a container that exits at once, and a stopped Unsloth is
  recreated (not started) after a setting it uses is changed, so it no longer
  keeps the old value. The old container's log and writable layer (for example
  packages installed with pip in its JupyterLab) go with it; `/workspace`,
  `/opt/unsloth-studio` and the data mounts are kept.
- Loadout Manager: starting `redis` without `AUTHENTIK_REDIS_PASSWORD`, or
  `langfuse` without `LANGFUSE_SALT`, is now refused with the missing name. On a
  host that predates the salt, run `bash scripts/init-secrets.sh --ensure-langfuse-salt`
  (the message says so; do not regenerate all secrets for it).
