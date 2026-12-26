# KOVATI OS — Component Spec 03
## Loadout Manager
*Profile switcher · NVLink topology diagram · switching state machine*

## Status as of 2026-12-25 (main 9d704f42)

Compared with `ui/src/pages/Loadout.jsx`, the components it renders, `ui/src/hooks/useLoadouts.js` and the loadout-manager routes in `loadout-manager/main.py` (`/loadouts`, `/status`, `/activate/{name}`, `/stop`). Markers in the text: **[Built]**, **[Changed]**, **[Not built]**, **[Unclear]**. The plan text below is left as written. Not in this plan but built since: custom loadouts (create, edit, delete through `POST /loadouts`, `PUT` and `DELETE /loadouts/{name}`) and the loadout assistant (`/api/assistant/*`).

| Section | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| 2. Layout | 0 | 1 | 0 | 0 |
| 3. NVLink Topology Diagram | 7 | 0 | 0 | 0 |
| 4. Profile Cards Grid | 8 | 4 | 1 | 0 |
| 5. Activate Flow | 1 | 2 | 0 | 0 |
| 6. Switching Banner | 2 | 1 | 2 | 0 |
| 7. `GET /loadouts` Response Schema | 0 | 1 | 0 | 0 |
| 8. API Calls | 2 | 2 | 0 | 0 |
| 9. Edge Cases | 2 | 2 | 0 | 0 |
| **Total** | 22 | 13 | 3 | 0 |

Not built (no issue for any of them): the VRAM breakdown tooltip on the Activate button, the GPU box pulse during the VRAM drain, and the static "~3–5 seconds" estimate.

---

## 1. Purpose

The Loadout panel is the most critical operator action surface. It is the only place where GPU resource allocation is changed. Everything else in the UI is read-only or manages individual services within a fixed allocation. The loadout panel controls which services run and which GPUs they own.

Design principle: **make the current state legible before making actions available**. The operator should understand what is happening before they commit to a change.

---

## 2. Layout

```
┌─────────────────────────────────────────────────────────┐
│ NVLink TOPOLOGY DIAGRAM (full width)                    │
│  [GPU 0]━━Bridge A━━[GPU 3]   [GPU 1]━━Bridge B━━[GPU 2]│
│  VRAM bars live inside each GPU box                     │
├─────────────────────────────────────────────────────────┤
│ SWITCHING BANNER (shown only during profile switch)     │
├─────────────────────────────────────────────────────────┤
│ PROFILE CARDS GRID (2-column, wraps to 3 on wide)      │
│  8 cards total                                          │
└─────────────────────────────────────────────────────────┘
```

**[Changed]** `ui/src/pages/Loadout.jsx` puts the loadout assistant (`ui/src/components/LoadoutAssistant.jsx`) between the switching banner and the cards, and the grid has a "+ New loadout" editor for custom loadouts (`ui/src/components/LoadoutEditor.jsx`); there is one card per loadout, not a fixed eight. Both came with the custom loadouts and assistant commit (12d95a2d).

---

## 3. NVLink Topology Diagram

Rendered as an inline SVG (not a canvas). The diagram is a live display of GPU state, not decorative. **[Built]** `ui/src/components/NVLinkTopology.jsx`

### Layout

```
  [GPU 0]━━━━━━━━━ Bridge A (56.25 GB/s) ━━━━━━━━━[GPU 3]

  [GPU 1]━━━━━━━━━ Bridge B (56.25 GB/s) ━━━━━━━━━[GPU 2]
```

Two rows × two GPUs. GPUs are ordered: row 1 = Bridge A pair (0, 3), row 2 = Bridge B pair (1, 2). This matches physical cable topology.

### GPU Box Contents **[Built]**, plus the GPU's role in words beside the box (#286)

Each GPU box (`80×56px` SVG rect):
- **Header**: `GPU {index}` — 10px, font-weight 600
- **VRAM text**: `{used}/{total} GB` — 9px, `--text2`
- **Utilization + Temp**: `{util}% · {temp}°C` — 8px, `--text3`

### Color States **[Built]** as CSS classes in `ui/src/components/NVLinkTopology.css` (#354); a GPU box is idle under 5 GiB used (`ui/src/components/NVLinkTopology.jsx`), not under 5%, and a bridge line goes active above 1 GiB

| State | Box Fill | Box Stroke | Bridge Line |
|-------|----------|------------|-------------|
| Idle (VRAM < 5%) | `rgba(107,114,152,.06)` | `--border` | `--border`, dashed |
| Inference active | `rgba(0,217,255,.12)` | `--cyan` | `--cyan`, dashed animated |
| Training active | `rgba(255,179,71,.12)` | `--amber` | `--amber`, dashed animated |
| Image gen active | `rgba(192,132,252,.12)` | `--purple` | `--purple`, dashed |

### VRAM Fill Bar (inside each GPU box) **[Built]** proportional to the GPU's reported total, not a fixed 24

A 6px-tall filled rect inside the box at the bottom, proportional to `vram_used_gb / 24`. Color matches box stroke.

### Bridge Lines **[Built]**

- Active bridge: `stroke-dasharray: 6,3`, animated `stroke-dashoffset` scrolling at 1s loop to show data flow
- Idle bridge: `stroke-dasharray: 4,4`, static, low opacity

### Bridge Labels **[Built]**

Centered between the two GPU boxes:
- `Bridge A · 56.25 GB/s` (when active: color `--cyan`)
- `Bridge B · 56.25 GB/s` (when idle: color `--text3`)

### SVG Dimensions **[Built]**

- ViewBox: `0 0 680 160`
- Left GPU column: x=10–90
- Right GPU column: x=270–350
- Bridge line: x1=90 → x2=270, y=center of row

---

## 4. Profile Cards Grid

`display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px;` **[Built]** `ui/src/components/ProfileGrid.css`

Eight cards, one per profile from `GET /loadouts`. **[Changed]** one per loadout in `loadout-manager/profiles.yaml` plus custom loadouts

### Card States

| State | Visual Treatment |
|-------|-----------------|
| Active | `border: 2px solid --cyan`, `background: rgba(0,217,255,.06)`, "ACTIVE" badge top-right **[Built]** `ui/src/components/ProfileCard.jsx`; the border takes the loadout's accent colour |
| Available | `border: 1px solid --border`, hover `--border2` **[Built]** |
| Incompatible | `opacity: 0.5`, lock icon overlay, hover shows tooltip **[Built]** |
| Switching in progress | All cards: Activate button disabled, spinner on active card **[Changed]** buttons are disabled; no spinner on a card |

### Card Structure

```
┌────────────────────────────────────┐
│                       [ACTIVE]     │  ← badge (9px, top-right)
│  inference-pair-a                  │  ← profile name (12px bold)
│  TP · GPU 0+3 · 32B–40B models    │  ← description (10px --text3)
│                                    │
│  [0■] [1□] [2□] [3■]              │  ← mini GPU diagram
│     Bridge A ━━━━━                 │  ← bridge indicator (if NVLink pair)
│                                    │
│  [vllm-pair-a] [ollama]            │  ← service tags
│                                    │
│  VRAM  ~48 GB · 96 GB avail ✓     │  ← VRAM check
│                                    │
│  [────────── Activate ──────────]  │
└────────────────────────────────────┘
```

**[Built]** `ui/src/components/ProfileCard.jsx`; custom loadouts also get Edit and Delete buttons.

### Mini GPU Diagram

Four small squares (20×16px each, gap 3px) representing GPUs 0–3.

Color states:
- Claimed by this profile: colored fill (cyan/amber/purple) + colored border
- Not claimed: empty fill + `--border`
- Number inside each square: GPU index

If the profile uses a NVLink pair, draw a thin line connecting the two claimed squares. **[Changed]** the bridge is named under the squares ("Bridge A ━━━━━"), not drawn between them

### VRAM Pre-Check

Computed client-side from current `/status` data: **[Built]** `VramCheck` in `ui/src/components/ProfileCard.jsx` (free = total minus used)
- `required_vram` = profile's required VRAM (from `/loadouts` response)
- `available_vram` = sum of `vram_free_gb` for GPUs claimed by the profile

Display:
- `~48 GB · 96 GB avail ✓` → green check if `available_vram > required_vram` **[Built]** in GiB
- `~48 GB · 12 GB avail ✗` → red, shows which profile is using the GPU **[Changed]** red, but does not name what holds the GPU

On Activate button hover, show a tooltip with the full breakdown. **[Not built]** no issue

### Incompatibility Lock

When a profile is incompatible with the currently active profile: **[Built]** lock badge, 0.5 opacity, the text below and a disabled button
- `opacity: 0.5` on the card
- Lock icon (🔒, 12px) in top-right instead of ACTIVE badge
- Tooltip on hover: `Incompatible with {active_profile} — stop {active_profile} first`
- Activate button: `disabled`, `cursor: not-allowed`

---

## 5. Activate Flow (State Machine)

```
IDLE
  │
  ├─ user clicks Activate
  │
CONFIRM (if training-lora-text or exclusive profile)
  │ Dialog: "This will stop all inference services. Confirm?"
  │
  ├─ user confirms → POST /activate/{name}
  │
SWITCHING
  │ - Poll /status every 1s
  │ - Show switching banner (see section 6)
  │ - All Activate buttons disabled
  │
  ├─ /status returns switching: false
  │
ACTIVE
  │ - New profile name in topbar tag
  │ - Card borders update
  │ - Activity feed logs the switch
  │ - Poll drops back to 3s
```

**[Changed]** `ui/src/components/ProfileGrid.jsx` posts `/activate/{name}` and `ui/src/hooks/useGpuStatus.js` polls 1 s while switching, but the activity feed gets the switch only when services were skipped or the assistant proposed it (`loadout-manager/main.py`).

### Confirmation Required For **[Changed]** a confirmation is asked before every switch while a loadout is active (or while `/status` is unknown), whatever the profile; there is no exclusive-profile rule

- Any profile that would stop currently-running inference services
- `training-lora-text` (always, exclusive)
- Any profile where `switching` from inference to training

### No Confirmation Required For **[Built]**

- Switching between stopped profiles
- Activating when no profile is active

---

## 6. Switching Banner

Shown when `switching: true` in `/status` response. Full-width, between topology and profile grid.

```
┌─────────────────────────────────────────────────────────┐
│  ⟳  SWITCHING TO inference-pair-a                      │
│                                                         │
│  [████████░░░░░░░░░░░░░░] stopping services…           │
│                                                         │
│  GPU VRAM draining — do not power off                   │
└─────────────────────────────────────────────────────────┘
```

**[Built]** `ui/src/components/SwitchingBanner.jsx`

**Animated progress bar**: Indeterminate (no known completion time). Shimmer animation left-to-right. **[Built]**

**Phase text** (from `/status` `switching_phase` field, if available): **[Changed]** the field is `phase`, with more steps (downloading images, checking free VRAM, cleaning up, rolling back): `ui/src/utils/switchPhase.js`
- `stopping services…`
- `draining VRAM…`
- `starting services…`

**GPU cards pulse** (in topology diagram): CSS `animation: borderPulse 1s ease-in-out infinite` on all active GPU boxes during the drain phase. **[Not built]** no issue. `ui/src/components/NVLinkTopology.css` has a `.gpu-box:has(+ .bridge-active)` pulse rule, but the box's next sibling is its VRAM bar, so the rule never matches

**Estimated time**: `~3–5 seconds` shown as static text. Remove once `switching: false`. **[Not built]** no issue

---

## 7. `GET /loadouts` Response Schema

```json
{
  "profiles": [
    {
      "name": "inference-pair-a",
      "description": "Tensor-parallel, GPU 0+3, 32B–40B",
      "gpus": [0, 3],
      "nvlink_pairs": [[0, 3]],
      "services": ["vllm-pair-a", "ollama"],
      "vram_required_gb": 48,
      "use_case": "32B–40B fast inference (NVLink A)",
      "accent": "cyan",
      "exclusive": false,
      "incompatible_with": ["training-lora-text", "training-lora-image"],
      "active": true
    }
  ]
}
```

**[Changed]** `GET /loadouts` (`loadout-manager/main.py`) returns an object keyed by loadout name, not a `profiles` list; GPUs are `exclusive_gpus`, there is `compatible_with` and `custom`, and no `use_case` or `exclusive`. `ui/src/hooks/useLoadouts.js` turns it into a list.

---

## 8. API Calls

| Action | Endpoint | Method | Notes |
|--------|----------|--------|-------|
| Load profiles | `/loadouts` | GET | On mount, then on each /status poll **[Changed]** on mount, after an edit or a change of active loadout, and every 60 s (#287) |
| Load GPU state | `/status` | GET | 3s / 1s adaptive **[Built]** |
| Activate profile | `/activate/{name}` | POST | Returns immediately; poll for completion **[Built]** |
| Stop all | `/stop` | POST | Requires confirmation dialog **[Changed]** Stop All is on the Dashboard's active loadout banner, not on the Loadout page |

---

## 9. Edge Cases

**Switching interrupted (service fails to start):** `/status` returns `switching: false` but `active_profile` is null or the previous profile. Show error banner: `⚠ Profile switch failed — {error_message}`. Offer "Retry" and "Stop All" buttons. **[Changed]** `/status` `last_error` is shown on the Dashboard banner and the backend rolls back to the previous loadout; no error banner or Retry button on the Loadout page (no issue)

**No profiles loaded:** Show empty state with "No profiles found — check profiles.yaml" message. **[Built]** "No loadouts found — check profiles.yaml"

**Profile with 0 GPU requirement (CPU-only):** Show mini GPU diagram with all four squares grayed. No VRAM check needed. **[Built]** "CPU-only loadout"

**All 96 GB in use (dual-stack active):** VRAM pre-check shows red for any profile that requires VRAM drain. Tooltip explains which services must stop. **[Changed]** red check only; no tooltip
