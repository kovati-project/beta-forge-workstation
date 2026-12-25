# TASK-063 — Validate Langfuse is connected to Postgres and accessible

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #31

## Current status (2026-12-25)

Line numbers are `docker/compose.storage.yml` at `eb62b903` unless another file is named.

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| `NEXTAUTH_URL` hardcoded to `http://10.10.10.2:3002` | Fixed | `921f2e5a` (branch `fix/langfuse-nextauth-url`, merged without a PR), then #192 | 143: `${LANGFUSE_URL:-https://langfuse.ai.local}`, the host Caddy serves. Test: `test_caddyfile_routes.py::test_langfuse_has_its_own_host_and_nextauth_url_matches` |
| Langfuse "on 3003, not 3002" | Fixed; the finding was wrong (see "Resolution") | #476 (#474) for the loopback binding | 128: `127.0.0.1:3002:3000`, loopback only; the LAN goes through Caddy. 3003 is OpenHands |
| Why Langfuse was not listening on 3002 | **Needs a host check** | - | one known cause is fixed: its health check could never pass (#31, see next row) |
| Postgres connection from inside the container | Fixed in code; **needs a host check** | #556 (#31) | the health check fails when Langfuse cannot reach its database: `wget .../api/public/health?failIfDatabaseUnavailable=true` (171-172). Test: `test_compose_health_290.py::test_langfuse_healthcheck_can_pass_in_its_image`. `scripts/healthcheck.sh` 553 probes `:3002` |
| Account creation | **Needs a host check** | - | a write; not done |

---

## Original findings (history)

*Written before the fixes above; the configuration and line numbers describe the code at that time.*

**Result: PARTIAL / FAIL on configuration** — Langfuse is running and reachable, but
**not on the port it is configured to advertise**.

### Evidence

| Port | Result |
| --- | --- |
| 3002 (expected) | connection refused — nothing listening |
| 3003 | HTTP 200 |

The listening-port sweep confirms 3003 is open and 3002 is not.

Postgres is up on 5432.

### The configuration defect

`docker/compose.storage.yml:65` hardcodes:

```
NEXTAUTH_URL=http://10.10.10.2:3002
```

Two faults in one line:

1. **Wrong host** — `10.10.10.2` is not an address this machine holds (see #28/#32);
   the workstation is 192.168.1.102/.103.
2. **Wrong port** — the service is actually served on 3003, not 3002.

`NEXTAUTH_URL` is what NextAuth uses to build callback URLs, so sign-in redirects
will be sent to an unreachable host on a closed port. Anyone who reaches the UI on
3003 directly will still fail at the auth round trip.

### Not covered

Confirming the Postgres *connection* from inside the container needs
`docker logs` / `docker exec`, and the `nestled` account is not in the `docker`
group. Account creation is a write and out of remit. Both deferred.

### Verdict

Reachability passes on 3003; configuration fails. Fix `NEXTAUTH_URL` to a resolvable
host and the correct port as part of #51.

### Resolution

**Correction to the findings above: Langfuse is not on 3003.** The compose files
publish Langfuse on host port **3002** (`docker/compose.storage.yml`,
`"3002:3000"`, container-internal port 3000). Port **3003** is published by
OpenHands (`docker/compose.codegen.yml`, `"3003:3000"`). No other
`docker/compose.*.yml` maps 3002 or 3003, so there is no port conflict, and the
README and `plan/PROJECT_PLAN.md` port tables agree (Langfuse 3002, OpenHands 3003).
The HTTP 200 on 3003 was therefore almost certainly OpenHands. "3002 refused" most
likely means the Langfuse container was not running at validation time, not that
it had moved to another port. The "Langfuse is running and reachable" verdict is
unsupported by the evidence.

**Fix (issue #31):** `NEXTAUTH_URL` in `docker/compose.storage.yml` is now
`${LANGFUSE_URL:-http://localhost:3002}` instead of the hardcoded, unroutable
`http://10.10.10.2:3002`. The port was already correct; the host was the defect.
`LANGFUSE_URL` is documented (commented out) in `docker/.env.example`. The
`10.10.10.2` references elsewhere in the repo are out of scope (#51).

**Still open (needs live host):** why the Langfuse container was not listening on
3002 (`docker ps -a`, `docker logs langfuse`) and the Postgres connection check
deferred under "Not covered".
