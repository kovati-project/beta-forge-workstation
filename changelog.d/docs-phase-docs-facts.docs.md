- The phase 07, 08 and 10 deployment pages match the code again: the Kohya
  container mounts `configs/kohya/` as `/configs` (with the command the template
  gives), the MCP images are built locally and `mcp-filesystem` serves four
  read-only folders, Alertmanager is a scrape target with its live config under
  `/data/loadout-manager/alertmanager/`, and Node Exporter listens on loopback and
  the Docker gateway only. A test reads these facts back from the repository.
