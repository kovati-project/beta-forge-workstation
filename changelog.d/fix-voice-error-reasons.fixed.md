- Voice: a Whisper or Piper that does not answer in time is no longer reported
  as "unreachable". `/api/voice/*` now says "did not answer within <limit> s; it
  may be busy" (504), "closed the connection without a complete answer" (502), or
  "unreachable" (502) only when no connection could be made, and `/voice/status`
  says the same for a `/health` that got no answer. On the Voice page, a request
  that got no answer from the loadout manager itself says so.
- Voice: Speak checks the text length before it is sent to Piper. A text over
  4096 characters, the piper-openai adapter's limit, is refused with a 422 that
  names the limit, instead of "Piper returned HTTP 400". The adapter's own 400 for
  a longer text or a voice it does not have gets a fixed text too.
