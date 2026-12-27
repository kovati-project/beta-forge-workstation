"""Two tests of one name in a file or class: Python keeps the last, so the first
never runs and nothing says so. ruff's rule for it (F811) is off for the tests,
because it also reports every imported fixture (see ruff.toml)."""
import ast
from pathlib import Path


def duplicates(source: str) -> list:
    found = []
    for scope in ast.walk(ast.parse(source)):
        if isinstance(scope, (ast.Module, ast.ClassDef)):
            seen = set()
            for node in scope.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if node.name in seen:
                        found.append(f"{node.name} (line {node.lineno})")
                    seen.add(node.name)
    return found


def test_the_check_finds_a_test_that_is_replaced():
    twice = "def test_a(): pass\n\n\nasync def test_a(): pass\n"
    assert duplicates(twice) == ["test_a (line 4)"]
    assert duplicates("class TestX:\n def test_a(self): pass\n def test_a(self): pass\n") == ["test_a (line 3)"]
    assert duplicates("def test_a(): pass\nclass TestX:\n def test_a(self): pass\n") == []


def test_no_test_file_defines_a_name_twice():
    tests = sorted(Path(__file__).parent.glob("*.py"))
    assert len(tests) > 100
    found = {p.name: d for p in tests if (d := duplicates(p.read_text(encoding="utf-8")))}
    assert found == {}
