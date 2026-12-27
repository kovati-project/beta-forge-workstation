- A loadout card shows what the loadout needs and how much GPU memory is free,
  without a tick or a cross. The red cross also stood on loadouts that could be
  started, on an idle host too.
- The last check of the setup wizard can pass on a host that has opted out of an
  optional service (`DISABLED_SERVICES` in `docker/.env`). One that is not running
  is listed as opted out and not counted. One that runs anyway is still checked.
- Operations → Services offers Restart for a service that has stopped or keeps
  restarting. Where Restart is off, the card says why, also for opted-out
  services, which used to be refused only after the click.
- "Download by repo id" suggests a folder name in lower case
  (`qwen2.5-32b-instruct`), the name the training wizard uses. For a model already
  in `/data/models/vllm` with capitals it suggests that folder, so the download
  asks first and does not make a second copy. If the list of models cannot be
  read, it asks before downloading.
- Expose: the MCP config export and the Copy buttons give the form Claude Code
  reads (`.mcp.json`), and Help explains how to connect Claude Code, with the SSH
  tunnel and the server's token. Claude Desktop cannot use these servers; the
  export was named for it and did not work there.
- Help: Expose says that Whisper and Piper are not served at
  `https://ai.local/v1`, and the Tools page no longer shows `&apos;` in a
  description.
