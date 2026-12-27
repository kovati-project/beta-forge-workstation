# UI plans

The design brief and the step specs for the control-plane UI, written in June 2026
before the UI was built. They are kept as written. Each file now starts with a
"Status as of" block, and its plan items carry a marker: **[Built]** (with the file or
route), **[Changed]** (built differently, with what changed), **[Not built]** (with the
issue, or "no issue") or **[Unclear]**. Paths in the markers are repository paths.

## Status as of 2026-12-25 (main 9d704f42)

Counts of the markers in each file. The brief and the master spec repeat what the step
specs describe item by item, so the total counts some items more than once.

| File | Built | Changed | Not built | Unclear |
|---|---|---|---|---|
| `plan/UI/ui-design-brief.md` | 44 | 24 | 14 | 0 |
| `plan/UI/Steps/00-master-spec.md` | 66 | 25 | 3 | 0 |
| `plan/UI/Steps/01-frontend-shell.md` | 37 | 11 | 1 | 0 |
| `plan/UI/Steps/02-dashboard.md` | 38 | 11 | 0 | 0 |
| `plan/UI/Steps/03-loadout-manager.md` | 22 | 13 | 3 | 0 |
| `plan/UI/Steps/04-tools-panel.md` | 31 | 16 | 4 | 0 |
| `plan/UI/Steps/05-training-workflows.md` | 15 | 8 | 13 | 0 |
| `plan/UI/Steps/06-resources-panel.md` | 14 | 13 | 20 | 0 |
| `plan/UI/Steps/07-expose-panel.md` | 20 | 8 | 4 | 0 |
| `plan/UI/Steps/08-monitor-panel.md` | 18 | 17 | 4 | 0 |
| `plan/UI/Steps/09-settings-panel.md` | 35 | 12 | 12 | 0 |
| `plan/UI/Steps/10-backend-api.md` | 12 | 17 | 6 | 0 |
| `plan/UI/Steps/11-firstboot-wizard.md` | 21 | 15 | 2 | 0 |
| `plan/UI/Steps/12-distro-productization.md` | 6 | 13 | 24 | 0 |
| **Total** | 379 | 203 | 110 | 0 |

In short:

- **Built much as planned:** the shell, Dashboard, Loadout page, Tools, Expose, the
  first-boot wizard, and most of Monitor and Settings.
- **Built differently:** Ollama was replaced by vLLM, so the Models tab and endpoints
  changed; Monitor became four tabs with Prometheus history; users moved to Admin;
  the jumpbox IP setting was removed; the backup schedule is the host's systemd timer;
  the sidebar gained Voice, Operations, Admin and Help.
- **Not built:** training jobs from the UI (start, stop and export answer 501, #267);
  dataset and checkpoint listing; LoRA loading; Caddy route toggles; and nearly all of
  the distro phase (tiers, license, ISO, air-gap, signed update snapshots, branding).
- **UI calls with no route behind them:** dataset upload (`POST /api/storage/upload`)
  and Re-embed (`POST /api/vectors/re-embed`) on the Resources page, known gaps in
  `MISSING` in `loadout-manager/tests/test_ui_api_contract.py`. The Tools
  "Managed by loadout" lock read a `managed_by_loadout` field that
  `GET /api/services` did not send; the API now sends it, and the card shows
  "Part of loadout <name>" without locking the switch (#705, PR #716).
- **The activity feed** gets few of the events the Dashboard plan lists: training and
  backups log nothing, and a loadout switch is logged only when services were skipped
  or the assistant proposed it.

`plan/UI/Steps/10-backend-api.md` also lists route by route where the specs differ from
the API, under "Routes as built".
