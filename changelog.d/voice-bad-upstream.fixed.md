- `/api/voice/voices` no longer answers 500 when Piper lists a voice whose name is
  not text; that voice is left out.
- `/api/voice/models` answers 502 when Whisper's list of loaded models is not a
  list, instead of passing the value on as `loaded`.
