- `scripts/whisper-realtime.py` always recorded from the first audio device; it now uses the system's
  default input.
- The same script stopped everything else while it waited for the microphone, and could hang after a
  failed send. The microphone is now read in the background: Ctrl+C sends what was already recorded
  before it exits, a failed microphone or connection ends with a message and exit code 1, and if Whisper
  cannot keep up, the oldest audio beyond 30 seconds is dropped with a warning.
