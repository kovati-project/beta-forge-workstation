- Monitor: the power limit in Hotspots and on the power history graph is the one each GPU reports, not a fixed
  230 W. It is left out when unknown, and the graph has no line when the cards differ. The VRAM graph's axis
  follows the largest card instead of 24 GiB. `GET /status` and `GET /api/metrics/gpu` report `power_limit_w`
  per GPU.
