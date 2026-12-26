# Changelog entries

Do not edit `CHANGELOG.md` in a pull request. Add one file here instead:

    changelog.d/<topic>.<group>.md

`<topic>` is any short name that no other pull request will use, for example the
branch name with `-` for `/`. `<group>` is one of `security`, `added`, `changed`, `removed`,
`fixed`, `docs`, `operations-scripts`, `monitoring`, `upgrade-notes`. A pull
request with entries in two groups adds two files.

The content is one or more Markdown bullets, exactly as they are to stand in
`CHANGELOG.md`: the first line starts with `- `, further lines of a bullet are
indented, and there are no headings.

`bash scripts/release.sh check` checks the files. At a release
`bash scripts/release.sh changelog` joins them into `CHANGELOG.md` and removes
them ([docs/releasing.md](../docs/releasing.md)). To correct an entry that is
already in `CHANGELOG.md`, edit `CHANGELOG.md`.

A pull request from before this folder existed may still add its entry to
`CHANGELOG.md`, but only until the next release: after that, git can merge the
entry into the section that was released. Move it to a file here instead.
