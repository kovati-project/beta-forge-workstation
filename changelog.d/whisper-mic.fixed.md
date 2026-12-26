- `scripts/whisper-realtime.py` did not work with the Whisper server this repository deploys
  (faster-whisper-server 0.5.0): it used a WebSocket address the server does not have and expected
  other replies. It now prints the words as the server sends them. The server ends a session after about
  2.5 s without speech (not in the first 5 s); the script says so and exits.
- The same script always recorded from the first audio device; it now uses the system's default input.
- It stopped everything else while it waited for the microphone, and could hang after a failed send.
  The microphone is now read in the background: Ctrl+C sends what was already recorded and waits for the
  last words, a second Ctrl+C quits at once (exit code 130), a failed microphone or connection ends with
  a message and exit code 1, and if Whisper cannot keep up, the oldest audio beyond 30 seconds is dropped
  with a warning.
- The message for a missing `pyaudio` or `websockets` now names the distribution packages; a PEP 668
  system refuses `pip3 install`.
