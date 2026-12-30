- `POST /api/voice/synthesize` no longer hands over a web page (or an empty or JSON
  answer) as `speech.wav` when the address in `PIPER_URL` answers 200 with something
  that is not audio. It checks for WAV audio (content type and RIFF/WAVE header) and
  otherwise answers 502 with a message that names what came back (for example
  `text/html`), never the body.
- `GET /api/voice/status` reports Piper and Whisper as ready only when their `/health`
  answers as that service does (`{"status": "ok"}` from piper-openai, `OK` from
  faster-whisper-server). Any other 200 is reported as
  `error: /health answered 200 with an unexpected response (...)`.
