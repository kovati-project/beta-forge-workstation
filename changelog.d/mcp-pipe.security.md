- Open WebUI is no longer given the MCP tokens (`MCP_AUTH_TOKEN` and
  `MCP_<SERVER>_TOKEN`): only the removed MCP pipe read them, and code installed
  in Open WebUI could too. Rotating an MCP token now recreates the MCP servers
  only, not Open WebUI; type the new token into its connection there. A Function
  or Tool of your own that read these variables finds them unset.
