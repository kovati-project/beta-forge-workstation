# Merge rehearsal: sweep PRs #141-#178 (2026-11-28)

Local rehearsal of merging every open sweep PR into `origin/main`, to show the
conflicts, how each was resolved, and whether the combined tree passes CI. Nothing
was merged on GitHub; no existing PR branch and no `main` was pushed to.

- Base: `origin/main` at `a2302fb` (Merge PR #107, feat/authentik-https)
- Branch: `rehearsal/sweep-merge` (this branch; draft PR, do not merge)
- Scope: 28 PRs: #141-#152, #156, #157, #159, #160, #162, #163, #165-#168, #170,
  #172, #173, #175, #177, #178. Skipped: #140 (as instructed), #118/#119 (target
  `integration/2026-11-14`, not `main`). PRs opened after the run started were ignored.
- Method: `git merge --no-ff origin/<head>` one PR at a time, each its own merge
  commit (so `git show <merge>` shows the resolution), then integration fixes as
  separate commits after the last merge.

Every PR listed targets `main` (the stacked ones too), so a child head contains its
parent's commits. Merging parent then child is clean; merging a child first would
absorb its parent.

## Merge order used (recommended)

Independents first, then each chain in order. Order inside the independents puts the
PRs that touch the same files (`tests.yml`, `ui/` components) next to each other.

| # | PR | Branch | Group |
|---|----|--------|-------|
| 1 | #141 | fix/monitoring-scrape-and-noise | independent |
| 2 | #142 | fix/schedule-routes | independent |
| 3 | #143 | fix/ui-api-contract | independent |
| 4 | #144 | fix/healthcheck-loadout-aware | independent |
| 5 | #145 | fix/gpu-persistence-mode | independent |
| 6 | #147 | fix/langfuse-trace-keys | independent |
| 7 | #148 | chore/ui-eslint | independent |
| 8 | #149 | fix/protect-live-models | independent |
| 9 | #150 | feat/log-export-and-nav-indicator | independent |
| 10 | #152 | fix/loadout-manager-nits | independent |
| 11 | #165 | fix/pin-images | independent |
| 12 | #166 | fix/setup-complete-flag | independent |
| 13 | #146 | fix/backup-sources-and-stale-volumes | chain 146 -> 167 |
| 14 | #167 | test/backup-restore-cycle | chain 146 -> 167 |
| 15 | #151 | fix/service-gates-and-storage-delete | chain 151 -> 157 -> 162 |
| 16 | #157 | fix/logs-mounts-restart | chain 151 -> 157 -> 162 |
| 17 | #162 | fix/log-stream-nonblocking | chain 151 -> 157 -> 162 |
| 18 | #156 | fix/gpu-safe-update-start | chain 156 -> 168 -> 172 |
| 19 | #168 | fix/script-defects | chain 156 -> 168 -> 172 |
| 20 | #172 | fix/update-system-images-orphans | chain 156 -> 168 -> 172 |
| 21 | #159 | fix/mutating-endpoints-report-truth | chain 159 -> 170 -> 175 -> 177 |
| 22 | #170 | fix/no-fabricated-data | chain 159 -> 170 -> 175 -> 177 |
| 23 | #175 | fix/operations-noops | chain 159 -> 170 -> 175 -> 177 |
| 24 | #177 | fix/rollback-and-ui-errors | chain 159 -> 170 -> 175 -> 177 |
| 25 | #163 | fix/mcp-shared-secret | chain 163 -> 173 |
| 26 | #173 | fix/mcp-filesystem-browser-auth | chain 163 -> 173 |
| 27 | #160 | fix/api-auth-csrf | chain 160 -> 178 |
| 28 | #178 | fix/auth-followups-caddy | chain 160 -> 178 |

#160 and #178 go last because they rewrite the most shared code (the access model,
`main.py`, `config.py`, the shell scripts); every earlier PR then conflicts with them
only once, in the conflict they own. In the table below "who absorbs it" assumes this
order, i.e. the PR that merges later is the one to rebase. If the order changes, the
other side of each pair absorbs the same change.

## Conflicts (textual)

10 of the 28 merges conflicted (#145, #148, #149, #150, #156, #168, #175, #177, #160, #178); the other 18 merged clean (including the heavy
overlaps in `config.py`, `compose.loadout.yml`, `compose.monitoring.yml`,
`.env.example` and `api/stack.py` between the chains).

| Merge | PR pair | File | Resolution | Absorbed by (rebase this) |
|-------|---------|------|------------|---------------------------|
| #145 | #144 + #145 | `.github/workflows/tests.yml` | Union of the syntax-check file list (`healthcheck.sh` + `enable-gpu-persistence.sh`); both new test steps kept | #145 |
| #148 | #143 + #148 | `ui/src/components/ActiveLoadoutBanner.jsx` | Kept #143 (`catch (error)` that alerts `error.message`); #148's bare `catch {` edit dropped, the variable is now used | #148 |
| #148 | #143 + #148 | `ui/src/components/TextLoRA1Dataset.jsx` | Kept #143's `getStorageList()` rewrite; #148's edits to the old try/catch fetch dropped | #148 |
| #149 | #144/#145 + #149 | `.github/workflows/tests.yml` | Union of syntax-check files (`update-system.sh` added) and test steps (`test-update-system-model-remove.sh`) | #149 |
| #150 | #148 + #150 | `ui/src/components/ServiceCard.jsx` | #150's `handleExport` rewrite wins (throws on HTTP error, uses `exportLines`); the `catch {` fall-back that #148 touched no longer exists. Leftover unused `catch (e)` is the lint fix below | #150 |
| #156 | #156 + #144/#145/#149/#167 | `.github/workflows/tests.yml` | Union of the syntax-check list. #156's steps (gpu-safe-start test, compose-parse step) kept inside the `scripts` job and placed **before** #167's new `backup-restore-cycle` job; a plain "keep both" puts them in the wrong job | #156 |
| #168 | #156 + #168 | `.github/workflows/tests.yml` | Took #168's `scripts/*.sh scripts/lib/*.sh ...` glob, which subsumes every explicit script name added by #144/#145/#149/#156 | #168 |
| #175 | #148 + #175 | `ui/src/components/ExternalAccessSection.jsx` | Took #175's read-only Caddy routes table (result identical to #175's file); #148's lint edits to the old toggle table go with it | #148 if it lands later, else #175 |
| #177 | #165 + #177 | `loadout-manager/api/stack.py` (`list_stack_images`) | Combined: #165's `Config.Image` reference, `(ref, id)` dedupe key and full image id as `digest`, plus #177's `previous_digest` from the recorded rollback state. #177's `[:64]` truncation of the digest not kept (it would not match `previous_digest`, which is the full id, and #165's test asserts the full id) | #177 |
| #160 | #147 + #160 | `loadout-manager/config.py` (`CONFIG_SCHEMA`) | #147's two `LANGFUSE_*` entries + #160's `LOADOUT_*` System entries | #160 |
| #160 | #165 + #160 | `docker/.env.example` | #165's image-tag block + #160's auth block; the stale pre-#160 "API access (#102)" paragraph dropped | #160 |
| #160 | #142 + #160 | `loadout-manager/main.py` | Kept #142's move of the static mount to the end of the file (so `/api` routes registered later are not shadowed) and re-applied #160's `api_access.STATIC_DIR = STATIC_DIR` inside the relocated block | #160 |
| #160 | #170/#177 + #160 | `loadout-manager/api/access.py` | Took #160's allowlist model (`OPEN_PATHS`, `OPEN_READ_PATHS`, `ADMIN_PREFIXES`), which replaces the `SENSITIVE_PREFIXES` list #170/#177 had extended. `/api/auth/users` and `/api/operations/logs` stay protected because nothing allowlists them. Caused a semantic break, see fix 1 | #160 |
| #160 | #156 + #160 | `scripts/start-all.sh` | Kept #156's `loadout_activate` block; #160's one-line `curl ... X-API-Key` is not needed because `scripts/lib/loadout-state.sh` already sends `LOADOUT_API_KEY` (as a Bearer token, which #160 accepts) | #160 |
| #178 | #148 + #178 | `.github/workflows/tests.yml` (ui job) | Both steps kept, each with its own `working-directory: ui`: `npm run lint` then `npm test` | #178 |
| #178 | #148 + #178 | `ui/package.json` | Both scripts (`lint`, `test`) | #178 |
| #178 | #175 + #178 | `ui/src/utils/operationsAPI.js` | Both imports: #175's `errorDetail`/`readSSE` helper and #178's `withBase` | #178 |
| #178 | #173 + #178 | `scripts/init-secrets.sh` | Both options and functions kept: `--ensure-mcp-token` (#173) and `--ensure-webhook-token` (#178), and both new secrets in the generated `.env`. The function bodies are byte-identical to each PR's own version | #178 |
| #178 | #144/#168 + #178 | `scripts/healthcheck.sh` | Kept #144's loadout-aware `check_optional` structure; applied #178's `/jupyter/login` URL to the JupyterLab check | #178 |
| #178 | #168 + #178 | `scripts/deploy-phase07.sh` | Kept #168's `START_JUPYTER` flow; applied #178's `/jupyter/login` probe and `/jupyter/` URL | #178 |

`tests.yml` conflicted in 5 of the 28 merges (#145, #149, #156, #168, #178), always on the syntax-check line and
the list of test steps. Landing the tests.yml-touching PRs in the order above, and
rebasing each right after the previous one merges, keeps each rebase to those two
hunks.

## Integration breakages (no textual conflict) and the fixes

After the last merge the combined tree had 7 failing pytest tests and 6 ESLint
errors (every PR passes on its own, see the per-PR table). Each fix is its own
commit on this branch.

| # | Commit | Symptom on the combined tree | Cause | Fix | Should really land in |
|---|--------|------------------------------|-------|-----|-----------------------|
| 1 | `fix(integration): /api/admin/security-policies ...` | `GET /api/admin/security-policies` raised `AttributeError` (HTTP 500); 3 failing tests in `test_no_fabricated_data.py` | #170 added the endpoint reading `access.SENSITIVE_PREFIXES`; #160 removed that constant for an allowlist | The endpoint now reports `open_paths` (`OPEN_PATHS | OPEN_READ_PATHS`) and `admin_prefixes`; Admin panel labels updated. #170's tests updated for the new report shape, for `/api/operations/services` now needing credentials (it is not in #160's allowlist; `/api/services` still is open) and for the default trusted proxy now being Caddy's `/32` (#178) | **#160** (rebase after the #170 chain), or #170 if #160 lands first. **Product decision to confirm:** the Operations reads are now credentialed on :8800 when enforcement is on, only reachable through Caddy sign-in |
| 2 | `test(integration): align #170 and #159 tests ...` | `test_service_ports_are_the_published_compose_ports` (mcp-fetch port is `None`) and `test_alertmanager_sees_the_renamed_file` | #163 stops publishing mcp-fetch on 3103, #170's test still expected it. #178 turns alertmanager's `command` into a one-string shell snippet (writes the webhook token first), #159's test expected a list of flags | Tests updated | #163 (for the port test) and #178 (for the alertmanager test) |
| 3 | `test(integration): give #151 and #177 docker fakes ...` | `/api/services` returned `image: None`, `/api/stack/images` returned 500 | #165 reads `container.attrs["Config"]["Image"]`; the fake containers in #151's and #177's tests have no `Config` | Fakes gained `Config.Image`; the #177 test also asserts the reported `image`/`digest` | #151 and #177 (their fixtures), rebased after #165 |
| 4 | `fix(config): LOADOUT_TRUSTED_PROXIES description ...` | none (documentation) | Typo in #178 itself: description says `172.29.250.2/32`, code, compose and docs say `.254` | Corrected | #178 |
| 5 | `fix(ui): lint errors from combining #148's ESLint config ...` | `npm run lint`: 6 errors | #150's `catch (e)` and #178's `catch (_)` (x2) are unused bindings that #148's rules reject; #178's `ui/tests/basePath.test.mjs` uses `URL`/`Headers`, which the config (browser globals for `*.js(x)` only) does not define for `.mjs` | `catch {` in the three places; new ESLint block giving `tests/**/*.mjs` Node globals | #150 (ServiceCard.jsx) and #178 (the rest) |

## Test results (combined tree, `rehearsal/sweep-merge`)

Commands follow `.github/workflows/tests.yml` as merged on this branch.

| Check | Result |
|-------|--------|
| pytest, py3.11.18 (`uv venv -p 3.11`, `requirements-dev.txt`), `python -m pytest -q -rxXs` in `loadout-manager/` | **1266 passed, 3 skipped, 10 xfailed**, 0 failed, no XPASS (strict xfails still all failing, as on main) |
| Shell syntax check (`scripts/*.sh scripts/lib/*.sh configs/drivers/verify-drivers.sh scripts/tests/*.sh`) | pass |
| `test-backup.sh` | 127 passed, 0 failed |
| `test-healthcheck.sh` | 20 passed, 0 failed |
| `test-verify-drivers.sh` | 19 passed, 0 failed (**flaky, see below**) |
| `test-enable-gpu-persistence.sh` | 24 passed, 0 failed |
| `test-update-system-model-remove.sh` | 28 passed, 0 failed |
| `test-gpu-safe-start.sh` | 105 passed, 0 failed |
| `test-script-defects.sh` | 149 passed, 0 failed |
| `test-backup-restore-cycle.sh` (real local docker, only `brc-test-*` scratch volumes, removed on exit) | PASS |
| `docker compose config -q` (inference/training/studio parse, bare `up` selects no GPU service) | pass |
| promtool v3.15.0 (`check rules` + `test rules`, via `prom/prometheus:v3.15.0`) | SUCCESS, 17 rules |
| UI `npm ci` | ok |
| UI `npm run lint` (#148) | 0 errors, 26 warnings (warnings are non-blocking by #148's config) |
| UI `npm test` (#178, `node --test`) | 6 passed |
| UI `npm run build` | built |
| `docker compose -f <file> config -q`, all 12 files in `docker/` | all 12 OK |

Beyond tests.yml (cheap, relevant to #163/#173/#165):
- `mcp-code-exec.yml` static steps: unit tests for the MCP auth proxies on py3.12
  (142 passed, 27 skipped: container-only) and the "no MCP server is published, all
  four take the token" render check pass. The container build/attack steps were not run.
- `scripts/tests/check-compose-images.sh`: no mutable tags; 14 images resolved, the
  rest hit the Docker Hub anonymous rate limit (reported as "unknown", exit 0).

Local-only gotcha (also true on #142 alone): `npm run build` writes
`loadout-manager/static/`, and #142's `test_schedule_routes.py` refuses to run over a
real UI build ("refusing to clobber a real UI build"), giving 2 errors. Run pytest
before the UI build or delete `loadout-manager/static/` first; CI does not hit it
because its jobs run on separate checkouts.

### Flaky test, not caused by the merge

`scripts/tests/test-verify-drivers.sh` fails intermittently (about 5-10% of runs:
3/60 on plain `origin/main`, 4/40 on this branch), in a different assertion each
time. `configs/drivers/verify-drivers.sh` runs under `set -euo pipefail` and does
`nvidia-smi --query-gpu=... | head -1`; the stub prints four lines, `head -1`
closes the pipe, the stub is killed by SIGPIPE (141) and `pipefail` aborts the
script. The same flake appeared once in the first run on this branch (it failed 2 of
19 assertions, then passed on re-run) and in 4 of the per-PR runs below. A retry
makes CI green; the fix is to avoid the early pipe close (`| sed -n 1p`, or read the
output into a variable first). Not changed here (out of scope, and it is on main).

### Each PR on its own

Every PR head was also checked out alone (git archive of `origin/<head>`): pytest,
the shell tests its own `tests.yml` lists, shell syntax check, `npm run build`, and
`npm run lint` / `npm test` where the PR defines them.

**No PR is broken on its own.** All 28 pass pytest (exit 0), the syntax check and the
UI build; #148 passes its lint and #178 its UI tests. The only failures in that run
were `test-verify-drivers.sh` on #167, #172, #177 and #178, which is the flake above
(none of those PRs touch it).

| PR | pytest | PR | pytest |
|----|--------|----|--------|
| #141 | 538 passed, 10 xfailed | #162 | 608 passed, 10 xfailed |
| #142 | 544 passed, 10 xfailed | #163 | 547 passed, 10 xfailed |
| #143 | 624 passed, 16 xfailed | #165 | 543 passed, 10 xfailed |
| #144 | 538 passed, 10 xfailed | #166 | 544 passed, 10 xfailed |
| #145 | 538 passed, 10 xfailed | #167 | 538 passed, 10 xfailed |
| #146 | 538 passed, 10 xfailed | #168 | 553 passed, 3 skipped, 10 xfailed |
| #147 | 546 passed, 10 xfailed | #170 | 682 passed, 9 xfailed |
| #148 | 538 passed, 10 xfailed | #172 | 553 passed, 3 skipped, 10 xfailed |
| #149 | 543 passed, 10 xfailed | #173 | 548 passed, 10 xfailed |
| #150 | 538 passed, 10 xfailed | #175 | 726 passed, 5 xfailed |
| #151 | 598 passed, 10 xfailed | #177 | 751 passed, 5 xfailed |
| #152 | 549 passed, 10 xfailed | #178 | 834 passed, 10 xfailed |
| #156 | 553 passed, 3 skipped, 10 xfailed | #159 | 598 passed, 10 xfailed |
| #157 | 606 passed, 10 xfailed | #160 | 723 passed, 10 xfailed |

## Notes for the real merges

- Rebase each later PR onto `main` after the previous one lands and re-run
  `tests.yml`; the cross-PR failures above only show once both sides are on `main`.
- #165 (pin images) changes what the services/stack endpoints read from a container
  (`Config.Image`): any test fake added by a PR that lands after it needs a `Config`.
- #160 changes which paths need credentials by default-deny; any PR adding a GET the
  dashboard polls without a sign-in (as opposed to through Caddy) must add it to
  `OPEN_READ_PATHS`. Nothing in the sweep needed that, but the Operations panel
  (#175) and Admin panel (#170) reads are now credentialed on :8800 when
  `LOADOUT_REQUIRE_AUTH` is on.
- Not exercised here: anything needing the workstation (GPU loadouts, Authentik,
  Caddy, the MCP container attack tests, deploy scripts against a live stack).
