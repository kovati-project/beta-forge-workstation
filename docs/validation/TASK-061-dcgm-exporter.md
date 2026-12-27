# TASK-061 — Validate DCGM exporter image compatibility with Ubuntu 26

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #29

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| Caveat: Prometheus not scraping the exporter usefully (unroutable address, #28) | Fixed; was not a DCGM problem | `c86e8816` (the other jobs) | the `gpu-dcgm` job has always used `dcgm-exporter:9400` (`configs/prometheus/prometheus.yml` 41-48); the `10.10.10.2` targets of #28 were other jobs, fixed in `c86e8816` and #106 (see TASK-060) |

Notes:

- The image is still `nvcr.io/nvidia/k8s/dcgm-exporter:3.3.6-3.4.2-ubuntu22.04`, now at
  `docker/compose.monitoring.yml` 108 (53 in the original). Since #255 and #345 it reads
  `configs/dcgm/counters.csv` (compose 127-132), the default counters plus thermal
  violation, ECC double-bit and NVLink CRC; whether that CSV loads on the host is not
  re-checked here (`docs/runbooks/dcgm-counters.md`).

---

## Original findings (history)

*Written before the fixes above; line numbers describe the code at that time.*

**Result: PASS** — the exporter runs and produces real GPU metrics.

### Evidence

`GET http://localhost:9400/metrics` returns HTTP 200 and **76** `DCGM_FI_DEV_*`
series. Port 9400 is listening on the host.

The compatibility concern in the original issue was that the pinned image
(`nvcr.io/nvidia/k8s/dcgm-exporter:...-ubuntu22.04`, `docker/compose.monitoring.yml:53`)
might not work on an Ubuntu 26 host. It does — the container image's own userspace
is independent of the host's, and it is talking to the driver successfully.

### Caveat

Prometheus is not currently scraping this exporter usefully; see #28. The exporter
is healthy, but its metrics are not reaching dashboards while the scrape config
points at an unroutable address.

### Verdict

Passes. No image change needed.
