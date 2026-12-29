- A byte that is not UTF-8 in `docker/.env`, even in a comment, no longer gives
  a bare 500 on the Settings, Secrets and MCP pages, a settings change or a
  secret rotation. They answer 503 with the same message as the setup wizard,
  nothing is written, and neither the answer nor the log quotes the file. The
  Authentik, Hugging Face, Langfuse, storage and runbook readers go on with the
  start-up environment, as they do when the file cannot be read for another reason.
