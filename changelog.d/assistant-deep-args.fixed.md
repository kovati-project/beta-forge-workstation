- Deeply nested JSON no longer ends in an internal error in the loadout
  assistant or the MCP server test. As for custom loadouts, anything nested
  more than 32 levels deep is refused: a model's tool arguments get a tool
  error the model is told about, and a model or MCP server reply gets 502.
