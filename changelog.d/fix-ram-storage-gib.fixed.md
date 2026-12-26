- RAM and storage were labelled GB and TB but are counted in binary units (#722, the
  follow-up to the VRAM relabelling). `GET /api/metrics/system` divides by 1024³ and
  1024⁴, so the Dashboard's RAM and Data Storage tiles and the Monitor's Host tile now
  say GiB and TiB. Container memory (`GET /api/metrics/containers`, cAdvisor bytes /
  1024²) is labelled MiB and GiB on the Monitor's Containers tile, its container table
  and Hotspots' top containers. Only labels changed: the field names (`ram_used_gb`,
  `ram_total_gb`, `storage_used_tb`, `memory_mb`) stay and are now documented as binary
  (`tests/test_system_metrics_units.py` pins the divisors). Figures that are decimal
  (`/ 1e9`: the setup wizard's hardware step, Operations' disk health, model sizes) still
  say GB.
