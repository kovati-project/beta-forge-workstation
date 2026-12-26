- The Piper speech adapter (`piper-openai`) could read the rest of a refused
  request as the next one on the same connection. It now reads the body before it
  answers, and closes the connection when it cannot.
- A broken answer from Piper, or a `response_format` that is not text, dropped the
  connection without an answer. They now give a 502 and a 400.
