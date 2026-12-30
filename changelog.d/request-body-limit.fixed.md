- Loadout Manager: a size limit for requests, 10 MB by default
  (`LOADOUT_MAX_REQUEST_MB` in `docker/.env`). A larger request is refused with 413,
  naming the limit. Audio uploads keep their own limit, `VOICE_MAX_UPLOAD_MB`.
- `VOICE_MAX_UPLOAD_MB` in `docker/.env` now reaches loadout-manager; before, it had no
  effect there.
