- `scripts/validate-phase12.sh` ended `READY` while speech output was broken. A speech
  request that fails, does not answer or returns no audio now fails the check, and the
  message names Piper.
- `scripts/validate-phase12.sh` only warned about a Whisper that was missing or not
  working. When the active loadout includes Whisper, a missing or stopped container, an
  API that does not answer and a failed transcription now fail the check, also during
  `deploy-all.sh --validate`. A loadout without Whisper skips these tests and says so.
  During a loadout switch the check fails: run it again.
- `scripts/validate-phase12.sh` could be silent for 20 minutes when transcription hung.
  It now says before each test how long it can take, and after a transcription that did
  not answer it sends no second one.
