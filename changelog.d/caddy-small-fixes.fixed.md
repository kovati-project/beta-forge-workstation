- Web addresses (Caddy): an app's address without the closing slash (`/grafana`, `/n8n`,
  `/jupyter`, `/loadout`, `/label-studio`, `/prometheus`, `/minio`, `/v1`) keeps its query
  when it redirects to the address with one, and so do `/webui`, `/dify`, `/openhands` and
  `/langfuse`, which redirect to the app's own hostname. HTTP/3 is no longer offered: only TCP 443 is
  published, so no browser could use it; HTTP/1.1 and HTTP/2 are as before. Applies once
  the new Caddyfile is copied to the host and Caddy is reloaded.
