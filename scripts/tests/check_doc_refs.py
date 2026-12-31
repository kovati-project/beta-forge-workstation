#!/usr/bin/env python3
"""Fail when a doc names a repo file that is not there.

Four checks, standard library only:

1. Every repo path a doc names exists. Looked at: markdown links (from the doc's
   folder), and words in backticks or code blocks that start with a top-level
   directory (TOP_DIRS). Plain prose is not looked at.
2. Every file directly in scripts/ is named in a table of scripts/README.md.
3. Every script that scripts/README.md names still exists.
4. The #section of a markdown link to a doc is a heading there (or an id="...").

A glob or a placeholder (phaseNN, <name>, $stack, {a,b}) must match something.
A reference that is right although no such file is in git goes in ALLOW, with the
reason. An entry that nothing uses fails too. Only files in git count, as in CI:
`git add` a new file before running this.

    python3 scripts/tests/check_doc_refs.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unicodedata
from fnmatch import fnmatchcase
from html import unescape
from pathlib import Path
from urllib.parse import unquote

# Docs that are not checked, and why.
SKIP = {
    "CHANGELOG.md": "history: names files as they were then",
    "docs/validation/": "dated test reports",
    "plan/archive/": "history",
    "changelog.d/": "CHANGELOG.md entries to be: may name files the change removes",
}
# Checked although it is in a skipped folder: it describes how things are now.
NOT_SKIPPED = {"changelog.d/README.md"}

# Reference (fnmatch pattern) -> why it is right although git has no such file.
ALLOW = {
    "docker/.env": "secrets file, made on the host by scripts/init-secrets.sh",
    "docker/.env.bak*": "backups of docker/.env, made on the host",
    "docker/postgres-roles.bak-*": "role backups, made by init-secrets.sh --sync-db-role-passwords",
    "docker/openhands.local-override.yml": "host-only compose override that the catch-up runbook removes",
    "docker/compose.agentic.override.yml": "override file that the reader creates",
    "configs/axolotl/my_run.yml": "the reader's own copy of qlora_4gpu.yml (phase 07 guide)",
    "configs/postgres/init.sql": "rendered on the host by scripts/init-secrets.sh",
    "configs/searxng/settings.yml": "rendered on the host by scripts/init-secrets.sh",
    "loadout-manager/static*": "UI build output, made on the host by scripts/deploy-ui.sh",
    "scripts/.data-disk": "written on the host by scripts/mark-data-disk.sh",
    "scripts/.deployed-commit": "written on the host by sync-and-deploy.ps1",
    "scripts/.last-applied-commit*": "state files that scripts/update.sh writes on the host",
    "./convert-fp8-block.py": "model card link; stage-hf-upload.sh puts the script beside the card",
    "docker/docker-bench-security": "a Docker image name, not a repo path",
    ".github/workflows/iso-build.yml": "planned file in the distro product spec, not built yet",
}

# mcp-servers/ is not a directory here: naming it is always a stale reference.
TOP_DIRS = (".github/", "configs/", "docker/", "docs/", "loadout-manager/",
            "mcp-servers/", "plan/", "scripts/", "ui/")

README = "scripts/README.md"

FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
CODE_SPAN = re.compile(r"(`+)(.+?)\1")
LINK = re.compile(r"\]\(\s*<?([^()\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
LINK_DEF = re.compile(r"^\s{0,3}\[[^\]^]+\]:\s+<?([^\s>]+)")
WORD_BREAK = re.compile(r"[\s\"'=;|&()\[\]]+")
# Ways to write "the repo checkout" in front of a path.
CHECKOUT = re.compile(r"^(?:\./|\$\{?(?:PWD|REPO|REPO_ROOT)(?::-[^}]*)?\}?/|"
                      r"\S*(?:beta|ai|beta-forge)-workstation/)+")
PLACEHOLDER = re.compile(
    r"<[^<>/]*>|\$\{[^}]*\}|\$\w+|\{[^{},]*\}|\.\.\.|…|"
    r"(?<![A-Z])(?:YYYYMMDD|HHMMSS|N{2,}|X{2,})(?![A-Z])")
COMMAND_SUBSTITUTION = re.compile(r"\$\((?!pwd\))[^()]*\)")
WINDOWS_PATH = re.compile(r"^(?:\.\\|(?:%s)\\)" % "|".join(re.escape(d[:-1]) for d in TOP_DIRS))
ACTION = re.compile(r"^docker/[\w-]+@")  # a GitHub action, docker/build-push-action@v6
BRACES = re.compile(r"\{([^{}]*,[^{}]*)\}")
# For the anchors of a doc: what may stand in front of a heading or a code fence
# (quote and list marks), and the forms a heading can have.
CONTAINER = re.compile(r"^(?:\s*(?:>|[-*+]\s|\d+[.)]\s))*\s*")
FENCE_OPEN = re.compile(r"(`{3,}(?=[^`]*$)|~{3,})")
HEADING = re.compile(r"#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
HTML_HEADING = re.compile(r"<h[1-6][^>]*>(.+?)</h[1-6]>", re.I)
UNDERLINE = re.compile(r"(?:=+|-+)\s*$")
COMMENT = re.compile(r"^ {0,3}<!--.*?-->", re.M | re.S)
HTML_ID = re.compile(r"<[a-z][^>]*\s(?:id|name)=(?:\"([^\"]+)\"|'([^']+)'|([^\s\"'>]+))", re.I)
LINE_ANCHOR = re.compile(r"L\d+(?:C\d+)?(?:-L\d+(?:C\d+)?)?")  # file.md?plain=1#L3
SCRIPT_NAME = re.compile(r"^(?:(?:lib|tests)/)?[\w.*<>${}-]+\.(?:sh|py|ps1)$")


def repo_files(root: Path) -> set[str]:
    """The files in git, so that a local run and CI see the same ones."""
    if (root / ".git").exists():
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            check=True, capture_output=True, text=True, encoding="utf-8").stdout
        return {f for f in out.split("\0") if f and os.path.lexists(root / f)}
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def with_dirs(files: set[str]) -> set[str]:
    paths = set(files)
    for f in files:
        parts = f.split("/")
        paths.update("/".join(parts[:i]) for i in range(1, len(parts)))
    paths.add(".")
    return paths


def glob_regex(pattern: str) -> re.Pattern:
    """Shell-like: * stays inside one directory, ** does not."""
    out = []
    for part in re.split(r"(\*\*|\*|\?)", pattern):
        out.append({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part)))
    return re.compile("".join(out) + r"\Z")


def expand_braces(ref: str) -> list[str]:
    m = BRACES.search(ref)
    if not m:
        return [ref]
    return [r for alt in m.group(1).split(",")
            for r in expand_braces(ref[:m.start()] + alt + ref[m.end():])]


def exists(ref: str, paths: set[str]) -> bool:
    for one in expand_braces(ref):
        one = PLACEHOLDER.sub("*", one)
        one = os.path.normpath(one).replace(os.sep, "/")
        if one in paths:
            continue
        if "*" not in one and "?" not in one:
            return False
        regex = glob_regex(one)
        if not any(regex.match(p) for p in paths):
            return False
    return True


def clean(word: str) -> str:
    """A word from code, without the checkout prefix, :line, #anchor and punctuation."""
    word = word.replace("\\$", "$")  # an escaped variable
    if WINDOWS_PATH.match(word):  # PowerShell: .\scripts\x.ps1
        word = word.replace("\\", "/")
    word = CHECKOUT.sub("", word.lstrip("<>`*").rstrip("`\\"))
    word = re.split(r"[:#]", word, maxsplit=1)[0]
    word = word.rstrip(".,!")
    if word.endswith(">") and word.count("<") < word.count(">"):
        word = word[:-1]
    return word


def words(code: str) -> list[str]:
    """Split a line of code; $(date ...) inside a file name is a placeholder."""
    code = COMMAND_SUBSTITUTION.sub("*", code).replace("$(pwd)/", "./")
    return [clean(w) for w in WORD_BREAK.split(code) if not ACTION.match(w)]


def parse(text: str):
    """Yield (line number, kind, value, in_table) for code words and link targets."""
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        mark = FENCE.match(line)
        if fence:
            if mark and mark.group(1).startswith(fence) and line.strip() == mark.group(1):
                fence = None
            else:
                for word in words(line):
                    yield number, "code", word, False
            continue
        if mark:
            fence = mark.group(1)
            continue
        table = line.lstrip().startswith("|")
        for span in CODE_SPAN.finditer(line):
            for word in words(span.group(2)):
                yield number, "code", word, table
        prose = CODE_SPAN.sub("code", line)
        targets = LINK.findall(prose)
        definition = LINK_DEF.match(prose)
        if definition:
            targets.append(definition.group(1))
        for target in targets:
            yield number, "link", target, table


def heading_text(text: str) -> str:
    """A heading as shown: without link targets, images, tags and emphasis marks."""
    kept: list[str] = []  # code spans and escaped characters are taken as they are

    def keep(value: str) -> str:
        kept.append(value)
        return f"\0{len(kept) - 1}\0"

    text = CODE_SPAN.sub(lambda m: keep(m.group(2)), text)
    text = re.sub(r"\\([!-/:-@\[-`{-~])", lambda m: keep(m.group(1)), text)
    text = re.sub(r"<((?:https?|mailto):[^>\s]+)>", lambda m: keep(m.group(1)), text)
    text = re.sub(r"!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])", "", text)
    text = re.sub(r"\[([^\]]*)\](?:\([^)]*\)|\[[^\]]*\])", r"\1", text)
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", text)
    text = re.sub(r"(?<!\w)(_+)(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", text)
    return re.sub("\0(\\d+)\0", lambda m: kept[int(m.group(1))], unescape(text))


def slug(heading: str) -> str:
    """The #anchor GitHub gives a heading, before numbering repeated ones."""
    # Kept: letters, accents and other marks, digits, "_" and the like, "-", and
    # the joiner inside some emoji. Python's \w is not the same set.
    return "".join(
        "-" if c == " " else c for c in heading_text(heading.strip()).lower()
        if c in " -\u200d" or unicodedata.category(c)[0] in "LM"
        or unicodedata.category(c) in ("Nd", "Pc"))


def anchors(text: str) -> set[str]:
    """Every #anchor of a doc: its headings and the ids it sets."""
    names: set[str] = set()

    def add(heading: str) -> None:
        base = name = slug(heading)
        again = 0
        while name in names:
            again += 1
            name = f"{base}-{again}"
        names.add(name)

    lines = COMMENT.sub("", text).splitlines()
    prose = []
    before = ""  # the line above, when it can be the text of an underlined heading
    number = 0
    while number < len(lines):
        raw = lines[number]
        line = CONTAINER.sub("", raw)
        number += 1
        mark = FENCE_OPEN.match(line)
        if mark:
            end = next((n for n in range(number, len(lines))
                        if closes(lines[n], mark.group(1))), None)
            if end is not None:  # else it is read as text: better one anchor too many
                number = end + 1
                before = ""
                continue
        prose.append(CODE_SPAN.sub("", line))
        heading = HEADING.match(line) or HTML_HEADING.match(line)
        if heading:
            add(heading.group(1))
        elif before and UNDERLINE.match(line):
            add(before)
        item = line != raw.lstrip()  # "- x" and then "---": not a heading
        before = "" if heading or item or "|" in line else line.strip()
    return names | {a or b or c for a, b, c in HTML_ID.findall("\n".join(prose))}


def closes(line: str, fence: str) -> bool:
    line = line.strip("> \t")
    return line.startswith(fence) and not line.strip(fence[0])


def check(root: Path, allow: dict[str, str]) -> list[str]:
    """Return one line per problem."""
    files = repo_files(root)
    paths = with_dirs(files)
    used: set[str] = set()
    problems: list[str] = []
    listed: set[str] = set()
    sections: dict[str, set[str]] = {}

    def has_section(doc: str, section: str) -> bool:
        if doc not in sections:
            sections[doc] = anchors((root / doc).read_text(encoding="utf-8-sig"))
        return section in sections[doc] or bool(LINE_ANCHOR.fullmatch(section))

    def report(where: str, ref: str, message: str) -> None:
        hits = [p for p in allow if fnmatchcase(ref, p)]
        used.update(hits)
        if not hits:
            problems.append(f"{where}: {message}: {ref}")

    for doc in sorted(f for f in files if f.endswith(".md")):
        if doc not in NOT_SKIPPED and any(
                doc == s or (s.endswith("/") and doc.startswith(s)) for s in SKIP):
            continue
        folder = os.path.dirname(doc)
        text = (root / doc).read_text(encoding="utf-8")
        for number, kind, value, in_table in parse(text):
            where = f"{doc}:{number}"
            if kind == "link":
                target = unquote(re.split(r"[#?]", value, maxsplit=1)[0])
                section = unquote(value.partition("#")[2])
                if re.match(r"[a-z][a-z0-9+.-]*:", value, re.I):
                    continue
                if not target:
                    ref = doc
                elif target.startswith("/"):
                    ref = os.path.normpath(target.lstrip("/"))
                else:
                    ref = os.path.normpath(os.path.join(folder, target))
                if ref not in paths:
                    report(where, target, "broken link")
                elif section and ref in files and ref.endswith(".md") and not has_section(ref, section):
                    report(where, f"{target}#{section}", "no such section")
                if not target:
                    continue
                value = ref
            elif value.startswith(TOP_DIRS):
                if not (exists(value, paths) or exists(os.path.join(folder, value), paths)):
                    report(where, value, "no such file")

            if doc != README:
                continue
            if kind == "code" and value.startswith("../"):
                ref = os.path.normpath("scripts/" + value)
                if SCRIPT_NAME.match(os.path.basename(ref)) and not exists(ref, paths):
                    report(where, value, "lists a script that is gone")
                continue
            name = value[len("scripts/"):] if value.startswith("scripts/") else value
            if not SCRIPT_NAME.match(name):
                continue
            if in_table:
                listed.add(name)
            homes = ("scripts/", "scripts/lib/", "scripts/tests/", "")
            # "scripts/x" that is gone was already reported above.
            if kind == "code" and name == value and not any(exists(h + name, paths) for h in homes):
                report(where, name, "lists a script that is gone")

    for script in sorted(files):
        folder, name = os.path.split(script)
        if folder != "scripts" or name == "README.md" or name.startswith("."):
            continue
        if name not in listed:
            report(README, name, "script is not in any table")

    for pattern in sorted(set(allow) - used):
        problems.append(f"check_doc_refs.py: unused ALLOW entry, remove it: {pattern}")
    return problems


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    problems = check(root, ALLOW)
    for line in problems:
        print(line)
    if problems:
        print(f"{len(problems)} problem(s). Fix the doc, or add an ALLOW entry with its reason "
              "in scripts/tests/check_doc_refs.py.")
        return 1
    print("doc references: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
