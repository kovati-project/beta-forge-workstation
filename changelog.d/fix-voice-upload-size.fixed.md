- Voice: speech-to-text checks the upload size while receiving. An upload over the
  limit (25 MB by default, `VOICE_MAX_UPLOAD_MB`) is refused with 413, naming the
  limit, as soon as it passes the limit, or at once when its declared length does;
  it is no longer stored whole before it is refused.
- Voice: when the temp disk is full during an upload, the error says that the disk
  is full (507), instead of "There was an error parsing the body" (400).
