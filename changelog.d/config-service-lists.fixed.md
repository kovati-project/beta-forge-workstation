- Loadout Manager: Unsloth is no longer treated as a batch job. A start from the
  Tools page now reports a container that exits at once, and a stopped Unsloth is
  recreated (not started) after a setting it uses is changed, so it no longer
  keeps the old value. Its old container log goes with the old container.
- Loadout Manager: starting `redis` without `AUTHENTIK_REDIS_PASSWORD`, or
  `langfuse` without `LANGFUSE_SALT`, is now refused with the missing name. On a
  host that predates the salt, run `bash scripts/init-secrets.sh --ensure-langfuse-salt`.
