- `setup-minio-buckets.sh`: the advice to check `MINIO_ROOT_PASSWORD` comes only when MinIO
  refuses the login. Otherwise it tries a few times, then says MinIO is not answering yet,
  with mc's reason and where to look. A hanging Docker or MinIO no longer holds the script
  (and `deploy-phase09.sh`) for ever.
- `pull-voice-models.sh`: a failed download says why (no such voice, disk full, network),
  has a time limit for a server that goes silent, and leaves no unfinished file behind, also
  after Ctrl-C.
- `pull-voice-models.sh`: check the voice name. A name that isn't a Piper voice name is
  refused before anything is downloaded, with an example of a right one. A voice of your own
  that is already in place is used as before.
- `pull-voice-models.sh`: says what root owns in the cache and prints the command that gives
  it to you, again after a failed Whisper download.
- `sync-checkpoints.sh`: a temporary file that cannot be written (a full `/tmp`) is reported
  as that, not as checkpoints that cannot be read.
- `sync-checkpoints.sh`: a MinIO that does not answer ends the run before anything is sent,
  instead of holding it and its lock. The upload itself has no time limit.
