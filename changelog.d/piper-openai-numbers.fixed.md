- `piper-openai` no longer crash-loops on a numeric setting that is not a number:
  an invalid or out-of-range `PIPER_PORT`, `PORT`, `PIPER_TIMEOUT`,
  `MAX_INPUT_CHARS`, `MAX_BODY_BYTES` or `CLIENT_TIMEOUT` is logged as a warning
  naming the variable, and the default is used. A blank value means the default.
