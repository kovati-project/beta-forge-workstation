# TASK-020 — Validate all profiles render in the UI

**Re-checked 2026-12-25 against main at `eb62b903`, from code only.** No host, docker or GPU
was touched. "Fixed" means fixed in code (and covered by tests where named), not validated on
the workstation. The current status is in the next section; everything from "Original
findings" on is kept as history.

**Issue:** #10. Closed on 2026-12-25.

## Current status (2026-12-25)

| Item | Status | Fixed by | Code on main |
|------|--------|----------|--------------|
| Root cause: `useLoadouts` read `data.profiles` from a dict | Fixed | `a5e61cd0` (branch `fix/ui-profiles-render`) | `normalizeLoadouts` `ui/src/hooks/useLoadouts.js:8`, used at :37. UI tests render the loadouts from a mocked `GET /loadouts` (`ui/tests/ui/loadout-opted-out.test.jsx`) |
| `loading={!profiles}` hid the loading state | Fixed | `a5e61cd0` | `ui/src/pages/Loadout.jsx:18`: `profiles === null && !error` |
| "Not addressed": `/loadouts` did not return `accent` and `nvlink_pairs` | Fixed | `1f906043` (#79) | `_profile_accent` `loadout-manager/main.py:598`, `_profile_nvlink_pairs` :610. Tests: `test_gpu_telemetry_api.py::test_loadouts_include_accent_and_nvlink_pairs`, `test_every_loadout_has_accent_and_nvlink_pairs` |
| Rendering against the live workstation | **Needs a host check** | - | - |

Profiles changed since: `inference-small` is gone, and `profiles.yaml` has 13 profiles now
(`inference-huihui-4gpu`, `inference-huihui-coder-4gpu` and `inference-huihui-fp8-dual` are new).

---

## Original findings (history)

Written before the fixes above. File names, line numbers, profile names and counts describe
the code at that time.

**Result: FAIL** — **zero** of 11 profiles render. The Loadout page's profile grid is
permanently empty.

### Count correction confirmed

`profiles.yaml` defines **11** profiles, not the 9 originally assumed. `GET /loadouts`
returns all 11:

```
inference-small        inference-pair-a      inference-pair-b
inference-4gpu         dual-stack            image-studio
training-lora-image    training-lora-text    training-unsloth
inference-4gpu-large   idle
```

The backend is correct and complete. The failure is entirely frontend.

### Root cause — response shape mismatch

`GET /loadouts` returns the profiles as **top-level keys of the response object**.
There is no `profiles` wrapper:

```
top-level keys: ['inference-small', 'inference-pair-a', ..., 'idle']
has "profiles" key: False
```

But `useLoadouts` reads exactly that key (`ui/src/hooks/useLoadouts.js:15`):

```js
setProfiles(data.profiles || []);
```

`data.profiles` is `undefined`, so `profiles` is set to `[]` on every poll — all 11
profiles are discarded immediately after a successful fetch.

### Consequence

The chain is unbroken from hook to render:

- `ui/src/pages/Loadout.jsx:8` — `const { profiles, error } = useLoadouts();`
- `ui/src/pages/Loadout.jsx:14` — `<ProfileGrid profiles={profiles} loading={!profiles} error={error} />`

`profiles` is `[]`, so `ProfileGrid` receives an empty array and renders no cards.
Worse, `loading={!profiles}` evaluates `![]` → `false`, so the grid does not even show
a loading state — the user sees a silently empty panel with no error and no spinner.
The fetch succeeded, so `error` is `null` too.

This also means **no profile can be activated from the UI at all**, since there is
nothing to click. It is very likely the practical reason the profile-activation
tasks (#11-#14, #17-#19) have never been exercised through the interface.

### Fix

One line. Either unwrap on the client:

```js
setProfiles(data.profiles || data || []);
```

or, better, normalise the object into the array shape `ProfileGrid` expects, keyed by
profile name — the API returns a dict, not a list, so a bare fallback still hands
`ProfileGrid` an object where it expects an array.

### Verdict

Fails. High severity: this is the primary control surface of the application and it
is empty. Fix is small and well understood.

### Resolution

Fixed on branch `fix/ui-profiles-render`.

- `ui/src/hooks/useLoadouts.js`: added `normalizeLoadouts()`, which converts the
  `/loadouts` dict into an array of profiles with `name` set from the key. It also
  derives `gpus` (numeric) from `exclusive_gpus` (strings), because `ProfileCard`
  reads `profile.gpus` for the GPU diagram and VRAM check.
- `ui/src/pages/Loadout.jsx`: `loading` is now `profiles === null && !error`, so the
  initial `null` state shows skeletons, `[]` shows the "No profiles found" message,
  and a fetch failure shows the error state.

Verified: `npm run build` succeeds; the normaliser was run under node against a
sample payload. Not verified: rendering against the live workstation.
Not addressed: `ProfileCard` also reads `accent` and `nvlink_pairs`, which
`/loadouts` does not return (defaults to cyan / no bridge indicator).
