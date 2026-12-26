- Deeply nested JSON no longer ends in an internal error in the loadout
  assistant, the custom loadout API or the MCP server test. Anything nested
  deeper than 64 levels is refused: a loadout sent to `/loadouts` gets 422,
  a model's tool arguments get a tool error the model is told about, and a
  model or MCP server reply gets 502.
