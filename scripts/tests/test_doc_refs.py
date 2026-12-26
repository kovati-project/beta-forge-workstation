#!/usr/bin/env python3
"""Tests for check_doc_refs.py on a temporary tree, then the check of this repository.

    python3 scripts/tests/test_doc_refs.py
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_doc_refs  # noqa: E402

TREE = {
    "scripts/README.md": "| Script | |\n| - | - |\n| `run.sh` | x |\n| `../top.ps1` | x |\n"
                         "| `deploy-phase03.sh` | x |\n",
    "scripts/run.sh": "",
    "scripts/deploy-phase03.sh": "",
    "top.ps1": "",
    "docs/guide.md": "",
    "configs/a.yml": "",
}


class CheckDocRefs(unittest.TestCase):
    def problems(self, files=None, allow=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in {**TREE, **(files or {})}.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            return check_doc_refs.check(root, allow or {})

    def one_problem(self, words, **kwargs):
        found = self.problems(**kwargs)
        self.assertEqual(len(found), 1, found)
        for word in words:
            self.assertIn(word, found[0])

    def test_clean_tree(self):
        self.assertEqual(self.problems(), [])

    def test_dead_reference(self):
        for text in ("see `scripts/gone.sh`",
                     "```bash\nbash scripts/gone.sh --now\n```",
                     "run `docker compose -f configs/gone.yml up`",
                     "see [it](gone.md)",
                     "[it]: ../docs/gone.md",
                     "`~/ai-workstation/scripts/gone.sh`",
                     "`beta-forge-workstation/scripts/gone.sh`",
                     "`${REPO_ROOT:-.}/scripts/gone.sh`",
                     "`$(pwd)/configs/gone.yml`",
                     "`scripts\\gone.ps1`"):
            with self.subTest(text):
                self.one_problem(["docs/new.md:", "gone"], files={"docs/new.md": text})

    def test_accepted_forms(self):
        text = """
`scripts/run.sh:12`, `./scripts/run.sh`, `$REPO/scripts/run.sh`, `configs/*.yml`,
`scripts/deploy-phaseNN.sh`, `scripts/deploy-phase\\$p.sh`, `docker/build-push-action@v6`,
`scripts\\run.sh`, `$(pwd)/configs/a.yml`, `beta-forge-workstation/scripts/run.sh`,
`scripts/<name>.sh`, `configs/{a}.yml`, `docs/`,
[relative](guide.md#part), [root](/configs/a.yml), [web](https://example.org/x.md),
plain prose may say scripts/gone.sh, and `other/gone.sh` is no top-level directory.
"""
        self.assertEqual(self.problems(files={"docs/new.md": text}), [])

    def test_glob_and_placeholder_must_match(self):
        for ref in ("configs/*.json", "scripts/validate-phaseNN.sh", "configs/{a,b}.yml"):
            with self.subTest(ref):
                self.one_problem(["docs/new.md:1", ref], files={"docs/new.md": f"`{ref}`"})

    def test_skipped_docs(self):
        files = {"CHANGELOG.md": "`scripts/gone.sh`", "plan/archive/old.md": "`scripts/gone.sh`",
                 "changelog.d/x.removed.md": "- `scripts/gone.sh`"}
        self.assertEqual(self.problems(files=files), [])
        self.one_problem(["changelog.d/README.md:1", "gone"],
                         files={"changelog.d/README.md": "`scripts/gone.sh`"})

    def test_missing_readme_entry(self):
        # A mention in prose is not an entry: it takes a table row.
        files = {"scripts/new.py": "", "scripts/README.md": TREE["scripts/README.md"] + "`new.py`\n"}
        self.one_problem(["not in any table", "new.py"], files=files)

    def test_readme_lists_a_gone_script(self):
        for ref in ("old.sh", "../old.ps1", "scripts/old.sh", "lib/old.sh", "tests/old.sh"):
            with self.subTest(ref):
                readme = TREE["scripts/README.md"] + f"| `{ref}` | x |\n"
                self.one_problem(["old."], files={"scripts/README.md": readme})

    def test_allow_entry(self):
        doc = {"docs/new.md": "`docker/.env`"}
        self.assertEqual(self.problems(files=doc, allow={"docker/.env": "made on the host"}), [])
        self.one_problem(["unused ALLOW entry", "docker/.env"], allow={"docker/.env": "made on the host"})

    def test_repository(self):
        root = Path(__file__).resolve().parents[2]
        found = check_doc_refs.check(root, check_doc_refs.ALLOW)
        self.assertEqual(found, [], "\n" + "\n".join(found))


if __name__ == "__main__":
    unittest.main()
