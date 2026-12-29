- If you pasted `mcp-pipe.py` into Open WebUI, delete that Function by hand (Admin
  Panel > Functions); it is a copy in Open WebUI's database and no update removes
  it. The update that brings this in may still say that `mcp-pipe.py` changed and
  to paste it over the pipe: the file is gone, there is nothing to paste.
- `update.sh` recreates Open WebUI without the MCP tokens. After a plain `git pull` it
  keeps them until it is recreated.
