# TASK-062 — Validate Grafana dashboards and datasource

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #30

## Current status (2026-12-25)

Line numbers are `docker/compose.monitoring.yml` at `eb62b903` unless another file is named.

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| Blocked: `admin/changeme` rejected, no working credential | **Needs a host check** | #404 (#416, #438) for the start-up guard | the password is `GF_ADMIN_PASSWORD` from `docker/.env` (72); a first start without it is refused (89-91). Test: `test_compose_health_290.py::test_grafana_refuses_a_first_start_without_an_admin_password` |
| Datasource and DCGM/Node Exporter dashboards not checked | Fixed in code; **needs a host check** | #106 (commit `e50b0124`) | provisioned from `configs/grafana/provisioning/` (mounted at 65): datasource `prometheus.yml` (uid `prometheus`, `http://prometheus:9090`), dashboards `dashboards/json/nvidia-dcgm.json` and `node-exporter-full.json` |
| Empty panels: 7 of 11 scrape targets on `10.10.10.2` (#28) | Fixed in code; **needs a host check** | `c86e8816`, #106 | see TASK-060: targets by container name in `configs/prometheus/prometheus.yml` |
| `GF_SERVER_ROOT_URL` on `10.10.10.2` (#51) | Fixed | #178 (commit `4e687261`) | 76: `https://ai.local/grafana/`, served from a sub-path (77). Tests: `test_caddyfile_routes.py`, `test_workstation_host.py` |

---

## Original findings (history)

*Written before the fixes above; the configuration described is the one at that time.*

**Result: PARTIAL** — Grafana is healthy; datasource and dashboard checks are blocked
on credentials.

### Verified

`GET http://localhost:3001/api/health`:

```json
{"database": "ok", "version": "13.0.2", "commit": "3fcdbc5a"}
```

Grafana is up, and its own database backend is healthy.

### Blocked

The issue's step 1 says to log in with `admin/changeme`. That credential is
**rejected**:

```json
{"message":"Invalid username or password","messageId":"password-auth.failed","statusCode":401}
```

This is good news for #35 — the default password has been changed — but it means the
datasource list, the Prometheus datasource health, and the DCGM/Node-Exporter
dashboards cannot be enumerated without the current credential.

### Note

Even once credentials are supplied, the Prometheus datasource will show incomplete
data: 7 of 11 scrape targets are down because they point at `10.10.10.2` (see #28).
Dashboards will render, but GPU and inference panels will be empty for those targets.

`GF_SERVER_ROOT_URL` (`docker/compose.monitoring.yml`) carries the same `10.10.10.2`
problem flagged in #51.

### Verdict

Reachability and backend health pass. Re-run with a working credential to finish the
datasource and dashboard half.
