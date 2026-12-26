# Releasing

A release is a git tag `vX.Y.Z` on `main`. Pushing the tag makes
`.github/workflows/release.yml` create the GitHub release with that version's
`CHANGELOG.md` section as the notes. No images are published and nothing is
deployed: a release only names a state of the repository. Deploying it to the
host is still `scripts/update.sh` / `scripts/deploy-ui.sh` (see the Upgrade
notes in the CHANGELOG entry).

## Where the version lives

| Place | Role |
|---|---|
| `VERSION` | Single source of truth, one line, `X.Y.Z`. |
| `ui/package.json`, `ui/package-lock.json` | Must equal `VERSION` (top-level version and `packages[""]`). |
| `CHANGELOG.md` | The newest `## [X.Y.Z] - date` entry must equal `VERSION`. |
| `changelog.d/` | Entries not yet in `CHANGELOG.md`; empty (but for its README) at a release. |
| `loadout-manager` | Reads `VERSION` at runtime: `GET /api/version`, FastAPI `version`, the UI sidebar. |

`scripts/release.sh check` verifies all of it (it also runs in CI, and
`loadout-manager/tests/test_version_api.py` checks the same).

## Versioning policy

While the project is pre-1.0 the version is `0.MINOR.PATCH`:

- **minor** (`0.3.0`): a feature sweep or anything that needs host steps after
  upgrading (new required settings, moved ports, recreated containers);
- **patch** (`0.2.1`): fixes only, no new host steps.

`1.0.0` is for when the owner decides the system is stable enough to promise
compatibility. Tags are `vX.Y.Z`, annotated, on a commit that is already on
`main`.

## Changelog entries

A pull request does not edit `CHANGELOG.md`; it adds a file
`changelog.d/<topic>.<group>.md` with its bullets, so that two pull requests do
not conflict. Groups and format: [changelog.d/README.md](../changelog.d/README.md).
`bash scripts/release.sh check` (also in CI) rejects a malformed file. To correct
an entry that is already in `CHANGELOG.md`, edit `CHANGELOG.md`.

A pull request that was open when a release was cut must not add to
`CHANGELOG.md` any more: git can merge its entry, without a conflict, into the
section just released. Move the entry to `changelog.d/` before merging it.

## Procedure

1. Branch from current `main`: `git switch -c release/X.Y.Z origin/main`. List the
   open pull requests that still edit `CHANGELOG.md` and ask their authors to move
   the entry to `changelog.d/`:
   `gh pr list --limit 200 --json number,files --jq '.[] | select(any(.files[]; .path == "CHANGELOG.md")) | .number'`.
2. `bash scripts/release.sh bump X.Y.Z` (writes `VERSION`, `ui/package.json` and the lockfile).
3. `bash scripts/release.sh changelog` moves the files in `changelog.d/` to the
   `## [Unreleased]` section of `CHANGELOG.md` and removes them. Then head that
   section `## [X.Y.Z] - YYYY-MM-DD` (above the previous release) and tidy it up:
   Keep a Changelog groups Security, Added, Changed, Removed, Fixed, plus Docs,
   Operations / Scripts, Monitoring and **Upgrade notes** (host steps the
   operator has to take). Reference PR numbers. Update the compare links at the
   bottom. The log since the last release:
   `git log vPREV..origin/main --merges --first-parent`. If the `changelog`
   command was interrupted, run `git restore CHANGELOG.md changelog.d` before
   trying again, or entries may be added twice. Check that no entry
   got into an earlier release: below `## [PREV]`, `git diff vPREV -- CHANGELOG.md`
   shows only corrections of what was there, and the links at the bottom.
4. `bash scripts/release.sh check --release` and
   `bash scripts/tests/test-release.sh`, then open a PR and merge it once CI is
   green.
5. On the merged `main` commit:
   ```
   git switch main && git pull --ff-only
   bash scripts/release.sh tag      # check, then a local annotated tag vX.Y.Z; never pushes
   git push origin vX.Y.Z
   ```
   (`git tag -a vX.Y.Z -m "Release X.Y.Z"` does the same by hand.)
   `tag` and the release workflow refuse while `changelog.d/` has entries, as
   they would be missing from the release notes. If a pull request merged after
   the release PR added one, tag the release PR's merge commit
   (`git switch --detach <commit>`). If that commit has one itself, run
   `release.sh changelog` again in a new PR. It puts the entries under a new
   `## [Unreleased]` heading: move them into the `## [X.Y.Z]` section by hand and
   delete that heading, or the release notes will not have them.
6. The `release` workflow verifies that the tag is on `main`, that it equals
   `v$(cat VERSION)` and that the files agree, then creates the GitHub release. It
   leaves a release that already exists, drafts included, as it is, so it can be
   run again (for tags after v0.3.0). If it fails, fix on `main`
   and move the tag: delete the tag locally and on the remote, and tag again.
   A tag that already has a published release should not be moved; use the next
   patch version instead.

## Which version does a host run?

- `curl -s http://localhost:8800/api/version` (add `-H "Authorization: Bearer $LOADOUT_API_KEY"` when `LOADOUT_REQUIRE_AUTH` is on; the route is not on the open allowlist) returns
  `{"version": "0.2.0", "build": "unknown", "commit": "unknown"}`. The UI shows
  the version under the product name in the sidebar (hover for build/commit when
  set). `build` and `commit` are optional: they are `KOVATI_BUILD` and `GIT_SHA`
  from `docker/.env` (or the shell that runs compose) and stay `unknown` when
  unset. No script sets them, on purpose: a value that only some commands set
  would change the container's compose config and recreate loadout-manager on
  alternating commands. If you want them, put fixed lines in `docker/.env` and
  recreate; use `git describe --tags` on the checkout for the exact commit.
- On the host checkout: `cat VERSION` and `git describe --tags` (after
  `git fetch --tags`).

`docker/compose.loadout.yml` mounts `../loadout-manager` over `/app` (the code
that runs is the checkout, not the image) and `../VERSION` at `/VERSION`. The
image build context is `loadout-manager/`, which cannot see the repository root,
so `VERSION` is not copied into the image; the bind mount is how the running
container gets it. Because it is a single-file mount and git replaces the file
on `git pull`, the container normally keeps reporting the version it was
created with until it is recreated (`bash scripts/deploy-ui.sh`), which is also
what loads the new code. A host that says `0.2.0` on `/api/version` while
`cat VERSION` says something newer has pulled but not redeployed. A host still running
code from before 0.2.0 has no `/api/version` at all (404).
