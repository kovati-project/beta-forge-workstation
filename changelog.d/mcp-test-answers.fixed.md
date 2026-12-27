- Expose: testing an MCP server no longer fails with an internal error when the server sends no usable
  name or version. When the server starts but doesn't list its tools, the message says why in plain
  words, and an error code that isn't a number goes to the log only.
