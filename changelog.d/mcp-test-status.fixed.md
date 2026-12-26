- Testing an MCP server no longer reports success with "0 tools" when listing
  its tools fails after a good start (error, timeout, unreadable or unexpected
  reply). The test and the tool list now answer 502 with the reason; an empty
  tool list is still a success.
