# TASK-012 — Validate active profile display

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #7. Still open.

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| Defect 1: reducer reads camelCase from a snake_case `/status` | Fixed | `83f05e5c` (branch `fix/ui-active-profile-state`); reducer moved to its own file in `14191845` (#288) | `SET_GPU_STATUS` in `ui/src/context/appReducer.js:49-62`. The UI tests feed snake_case `/status` (for example `polling-freshness.test.jsx`, "a /status or /api/services answer with nothing new keeps the same state object"); none asserts the banner text yet |
| Defect 2: active profile lost on restart | Fixed in code; **needs a host check** | `40903276` (#48, closed) | `load_state` `loadout-manager/main.py:324`, called at import (:352). Tests: `test_switch_teardown.py::test_persisted_switching_true_is_not_restored_after_restart`, `test_correctness_289.py::test_switch_cut_off_by_a_restart_is_not_left_running` |
| The FAIL verdict: banner shows the active profile on the workstation | **Needs a host check** | - | tracked by #7 (open) |

---

## Original findings (history)

Written before the fixes above. File names, line numbers, profile names and counts describe
the code at that time.

**Result: FAIL** — two independent defects, either of which alone would break the
display. The banner cannot show an active profile under any circumstances.

### Defect 1 — frontend reads field names the API does not send

`useGpuStatus` passes the raw `/status` JSON straight through
(`ui/src/hooks/useGpuStatus.js:14`, `setGpuStatus(data)`), and `setGpuStatus`
dispatches it unchanged as the reducer payload
(`ui/src/context/AppContext.jsx:65-67`). The reducer then destructures **camelCase**
keys from a **snake_case** payload (`AppContext.jsx:22`):

| Reducer expects | API sends | Result |
| --- | --- | --- |
| `activeProfile` | `active_profile` | `undefined` |
| `runningServices` | `running_services` | `undefined` |
| `switching` | `switching` | works |
| `gpus` | `gpus` | works |

Because the reducer merges with `activeProfile: activeProfile \|\| state.activeProfile`
(`AppContext.jsx:25`), an `undefined` read falls back to the previous value — which
is seeded `null` (`AppContext.jsx:8`). `state.activeProfile` is therefore
**permanently `null`**, so `ActiveLoadoutBanner` always takes its empty branch
(`ui/src/components/ActiveLoadoutBanner.jsx:43-48`, "No active profile — select a
loadout to begin") and never reaches the render at line 84.

`runningServices` is broken by the same mismatch and never populates.

### Defect 2 — backend reports no active profile while hardware says otherwise

`GET /status` returns:

```json
{"active_profile":null,"switching":false,"last_switched":null,"running_services":[],"gpus":[]}
```

Concurrently, `nvidia-smi` shows ~23 GB resident on GPU0 and ~22 GB on GPU3 — the
NVLink Bridge A pair (`nvidia-smi topo -m` confirms `NV4` between GPU0 and GPU3),
which is exactly the `inference-pair-a` GPU assignment. A vLLM model is loaded and
serving, yet the manager reports no active profile and no running services.

This is the in-memory `state` dict (`loadout-manager/main.py:72`) having lost its
contents across a process restart — the condition #48 exists to fix.

### Verdict

Fails on both counts. Defect 1 is a one-line-per-field fix in the reducer and is
independently actionable now; the banner will stay blank even after #48 lands
unless it is fixed. Defect 2 is #48's scope.

### Resolution

**Defect 1 fixed** (branch `fix/ui-active-profile-state`). The `SET_GPU_STATUS`
reducer in `ui/src/context/AppContext.jsx` now maps the snake_case `/status`
fields (`active_profile`, `running_services`, `last_switched`) to the camelCase
state shape (`activeProfile`, `runningServices`, `lastSwitched`; camelCase input
is still accepted). `lastSwitched` was previously never populated from `/status`
and now is. The `|| state.activeProfile` merge was replaced by an `undefined`
check, so an explicit backend `null` clears the active profile instead of being
masked by a stale value.

Verified statically: reducer exercised in node with a realistic payload
(profile set, then null) and `npm run build` succeeds. Not verified against the
live workstation.

**Defect 2** is tracked in #48 (commit 4090327); `loadout-manager/main.py` now
calls `load_state()` at startup, restoring `active_profile`, `last_switched`
and `running_services`. Not touched here.
