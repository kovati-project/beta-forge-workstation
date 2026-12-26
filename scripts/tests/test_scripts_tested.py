#!/usr/bin/env python3
"""Tests for check_scripts_tested.py on a temporary tree, then the check of this repository.

    python3 scripts/tests/test_scripts_tested.py
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_scripts_tested as subject  # noqa: E402

TEST = "scripts/tests/test-run.sh"
TREE = {
    "scripts/run.sh": "#!/bin/bash\nsource lib/part.sh\n",
    "scripts/lib/part.sh": "",
    "scripts/bare.sh": "",
    TEST: 'bash "$ROOT/scripts/run.sh"\n',
    ".github/workflows/tests.yml": f"      - run: bash {TEST}\n",
}
TESTED = {"scripts/run.sh": TEST, "scripts/lib/part.sh": (TEST, "scripts/run.sh")}
UNTESTED = {"scripts/bare.sh": "no stub for it"}


class CheckScriptsTested(unittest.TestCase):
    def problems(self, files=None, tested=None, untested=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in {**TREE, **(files or {})}.items():
                if text is None:
                    continue
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            return subject.check(root, TESTED if tested is None else tested,
                                 UNTESTED if untested is None else untested)

    def one_problem(self, words, **kwargs):
        found = self.problems(**kwargs)
        self.assertEqual(len(found), 1, found)
        for word in words:
            self.assertIn(word, found[0])

    def test_clean_tree(self):
        self.assertEqual(self.problems(), [])

    def test_new_script_without_a_test(self):
        for name in ("top.ps1", "scripts/new.sh", "scripts/lib/new.sh", "configs/a/new.sh.in",
                     "docker/x/new.sh", "loadout-manager/new.sh", "ui/new.sh",
                     "new-folder/new.sh", "scripts/no-extension"):
            with self.subTest(name):
                self.one_problem([name, "no test is recorded", "UNTESTED"],
                                 files={name: "#!/usr/bin/env bash\n"})

    def test_out_of_scope(self):
        files = {name: "#!/bin/sh\n" for name in (
            "scripts/tests/helper.sh", "docker/mcp/x/tests/run.sh")}
        files.update({"scripts/tool": "#!/usr/bin/env python3\n", "docker/Dockerfile": "FROM x\n"})
        self.assertEqual(self.problems(files=files), [])

    def test_listed_script_has_a_test_now(self):
        self.one_problem(["scripts/run.sh", "remove it from UNTESTED"],
                         untested={**UNTESTED, "scripts/run.sh": "old"})

    def test_entry_for_a_script_that_is_gone(self):
        self.one_problem(["scripts/bare.sh", "no such script"], files={"scripts/bare.sh": None})
        self.one_problem(["scripts/old.sh", "no such script"],
                         tested={**TESTED, "scripts/old.sh": TEST})

    def test_listed_without_a_reason(self):
        self.one_problem(["scripts/bare.sh", "why"], untested={"scripts/bare.sh": " "})

    def test_wrong_test_entry(self):
        only = {"scripts/run.sh": TEST}
        untested = {**UNTESTED, "scripts/lib/part.sh": "x"}
        workflow = ".github/workflows/tests.yml"
        for words, files in (
                ("is gone", {TEST: None}),
                ("no CI workflow runs", {workflow: "      - run: bash scripts/tests/other.sh\n"}),
                ("no CI workflow runs", {workflow: f"      # - run: bash {TEST}\n"}),
                ("no CI workflow runs", {workflow: f"    paths:\n      - {TEST}\n"}),
                ("does not name it", {TEST: "# runs run.sh\nbash scripts/dry-run.sh\n"})):
            with self.subTest(words, files=files):
                self.one_problem(["scripts/run.sh", words], tested=only, untested=untested,
                                 files=files)

    def test_the_help_loop_is_no_test(self):
        loop = "scripts/tests/test-script-help.sh"
        self.one_problem(["scripts/run.sh", "every script"],
                         tested={**TESTED, "scripts/run.sh": loop},
                         files={loop: "run.sh\n", ".github/workflows/x.yml": f"run: bash {loop}\n"})

    def test_library_reached_through_a_script(self):
        lib = "scripts/lib/part.sh"
        for words, files in (
                ("does not source it", {"scripts/run.sh": "#!/bin/bash\necho part.sh\n"}),
                ("does not source it", {"scripts/run.sh": "# source lib/part.sh\n"}),
                ("does not name scripts/run.sh", {TEST: "bash scripts/other.sh\n"})):
            with self.subTest(words, files=files):
                found = self.problems(files=files)
                self.assertTrue(any(lib in line and words in line for line in found), found)
        self.one_problem([lib, "is gone"],
                         tested={**TESTED, lib: (TEST, "scripts/gone.sh")})

    def test_pytest_suite(self):
        test = "loadout-manager/tests/test_run.py"
        files = {test: 'SCRIPT = "run.sh"\n'}
        step = "      - run: python -m pytest -q{}\n        working-directory: loadout-manager\n"
        tested = {**TESTED, "scripts/run.sh": test}
        files[".github/workflows/py.yml"] = step.format(" --cov")
        self.assertEqual(self.problems(files=files, tested=tested), [])
        # a run of named files does not run this one
        files[".github/workflows/py.yml"] = step.format(" tests/test_other.py")
        found = self.problems(files=files, tested=tested)
        self.assertTrue(any("no CI workflow runs" in line for line in found), found)

    def test_repository(self):
        root = Path(__file__).resolve().parents[2]
        found = subject.check(root, subject.TESTED, subject.UNTESTED)
        self.assertEqual(found, [], "\n" + "\n".join(found))


if __name__ == "__main__":
    unittest.main()
