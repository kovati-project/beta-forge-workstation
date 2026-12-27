- `scripts/setup-ufw.sh --check` now also reports a published port as fronted by
  Caddy when Caddy uses the container name or a network alias of the service. Port
  8800 of the Loadout Manager was left out for that reason.
