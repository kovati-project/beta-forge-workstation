- `pull-voice-models.sh`: download the voice as the user, then move it into place. The
  download goes to a temporary folder (in `TMPDIR`, else `/tmp`), which needs up to about
  120 MB free.
- `pull-voice-models.sh`: it no longer changes the owner of other files in
  `/data/models/piper`.
- `pull-voice-models.sh`: if `/data/models/piper` is a link, uid 911 (Piper's user) has to
  be able to write to the folder it leads to. The script says so before the Whisper
  download, with the next step (start Piper once with `deploy-phase12.sh`).
- `pull-voice-models.sh`: two runs at the same time no longer get in each other's way.
- `pull-voice-models.sh`: under `sudo -u` the Whisper cache folder goes to the user of the
  run, not to the caller. A failed Whisper download says so when the folder belongs to
  another user.
- `setup-storage*.sh` and `pull-voice-models.sh`: narrow the printed find command
  (`-execdir`).
