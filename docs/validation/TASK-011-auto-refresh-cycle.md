# TASK-011 — Validate auto-refresh cycle

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #6. Closed on 2026-09-04.

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| Value-changes-over-time half, blocked on #5 | **Needs a host check** | #5's blocker is fixed in code (see TASK-010) | `/status` now carries `gpus` and `gpu_telemetry` (`loadout-manager/main.py:1552-1568`) |

Changed since: polling goes through the shared `usePoll` hook (`ui/src/hooks/usePoll.js`).
`useGpuStatus` still polls every 3000 ms and every 1000 ms while switching
(`STATUS_POLL_MS` / `STATUS_POLL_SWITCHING_MS`, `ui/src/hooks/useGpuStatus.js:6-7`); polls pause
while the tab is hidden, and `/loadouts` is no longer polled every 3 s
(`ui/tests/ui/polling-freshness.test.jsx`). The interval table below is the original one.

---

## Original findings (history)

Written before the fixes above. File names, line numbers, profile names and counts describe
the code at that time.

**Result: PASS (mechanism)** — polling is correctly implemented. The refreshed
*payload* is empty for GPU data, but that is #5's defect, not this one's.

### Findings

The original issue's correction is accurate: there is no `setInterval(refresh, 5000)`
in the Dashboard. Polling lives in hooks, each with its own cadence:

| Hook | Endpoint | Interval |
| --- | --- | --- |
| `useGpuStatus` | `/status` | 3000 ms — 1000 ms while `state.switching` |
| `useLoadouts` | `/loadouts` | 3000 ms |
| `useServices` | `/api/services` | 10000 ms |
| `useSystemMetrics` | — | 10000 ms |
| `useActivity` / `useAlerts` | — | 30000 ms |
| `GPUTelemetrySection` | — | 5000 ms (component-local) |

`useGpuStatus` (`ui/src/hooks/useGpuStatus.js:24-26`) adapts its cadence during a
profile switch, which is the behaviour the task asks for. Every hook clears its
interval on unmount, so there is no timer leak.

### Method note

The issue's step 2 (`docker exec ollama ollama run mistral:7b ...`) would start a
GPU workload — a state change on the box, outside the read-only remit. Instead the
polling contract was verified from source and `/status` was sampled twice 5s apart.

### Evidence

Two `/status` samples, 5s apart, are byte-identical:

```json
{"active_profile":null,"switching":false,"last_switched":null,"running_services":[],"gpus":[]}
```

This is consistent with polling working and the payload genuinely not changing —
`gpus` is empty on both reads because of #5, so a value-changed assertion cannot be
made from GPU telemetry until that is fixed.

### Verdict

The auto-refresh cycle is implemented correctly. Re-run the value-changes-over-time
half of this task once #5 restores GPU telemetry.
