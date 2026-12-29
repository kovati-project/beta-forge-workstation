- `healthcheck.sh` now also checks Alertmanager, the Authentik worker, the MCP browser server,
  Dify's Redis and code sandbox (with the rest of Dify) and rembg (when the active loadout has
  it, or it is running). One of these being down went unnoticed, and now fails the check.
- `healthcheck.sh` showed a GPU's used and free memory as `used/free`, which reads as used of
  total. It now shows used and total. The share of RAM in use was wrong when used and total
  were shown in different units.
- `healthcheck.sh` counts the data disk as the dashboard and the full-disk alert do: space
  reserved for root counts as used. The percentage can read higher than before, and the warning
  above 85% can come earlier.
