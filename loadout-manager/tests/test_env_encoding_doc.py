"""
The documented way to convert a docker/.env in the wrong encoding, run as written
(docs/security-api-access.md, "When docker/.env cannot be read").

A wrong conversion can exit 0 and write garbage that is valid UTF-8: the 503
lifts and sign-in is off. So the block must replace the file only when the result
still has its settings, and keep the original. Values here are fake.
"""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

DOC = Path(__file__).resolve().parents[2] / "docs" / "security-api-access.md"
# A comment first: the line a byte-order mark or a wrong decoder damages is then
# no setting, so the setting names alone would not notice.
TEXT = ("# fake settings, caf\u00e9\n"
        "LOADOUT_REQUIRE_AUTH=true\n"
        "LOADOUT_ADMIN_GROUP=op\u00e9rateurs\n"
        "POSTGRES_PASSWORD=fake-password\n")

pytestmark = pytest.mark.skipif(
    os.name != "posix" or not all(map(shutil.which, ("bash", "iconv", "grep", "tr"))),
    reason="the documented commands are for the host's shell")


def _block() -> str:
    blocks = re.findall(r"^( *)```bash\n(.*?)^\1```$", DOC.read_text(encoding="utf-8"),
                        re.M | re.S)
    (indent, body), = [(i, b) for i, b in blocks if "bak-converted" in b and "iconv" in b]
    return "".join(line[len(indent):] for line in body.splitlines(keepends=True))


def _convert(tmp_path, content: bytes, encoding: str, before: str = ""):
    """Run the block on ``content``, after ``before``; (docker/.env, the copies it
    kept, its output)."""
    env = tmp_path / "docker" / ".env"
    env.parent.mkdir()
    env.write_bytes(content)
    env.chmod(0o640)
    inode = env.stat().st_ino
    script = _block()
    assert script.startswith("from=CHANGE-ME\n")
    done = subprocess.run(["bash", "-c", before + script.replace("CHANGE-ME", encoding, 1)],
                          cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert env.stat().st_ino == inode, "the single-file mount would keep the old file"
    assert stat.S_IMODE(env.stat().st_mode) == 0o640
    copies = sorted(env.parent.glob(".env.bak-encoding-*"))
    for copy in copies:
        assert stat.S_IMODE(copy.stat().st_mode) & 0o077 == 0
    return env, copies, done.stdout


@pytest.mark.parametrize("written, stated", [
    ("utf-16", "utf-16"),           # with a byte-order mark, as an editor saves it
    ("latin-1", "latin1"),
    ("cp1252", "cp1252"),
])
def test_converts_and_keeps_the_settings_and_the_original(tmp_path, written, stated):
    from api.envfile import read_env
    original = TEXT.encode(written)
    env, copies, out = _convert(tmp_path, original, stated)
    assert out.startswith("converted;"), out
    assert env.read_bytes() == TEXT.encode("utf-8")
    assert read_env(env)["LOADOUT_REQUIRE_AUTH"] == "true"
    assert [c.read_bytes() for c in copies] == [original]
    assert not (env.parent / ".env.bak-converted").exists()


def test_a_write_that_fails_partway_says_the_file_may_be_incomplete(tmp_path):
    original = TEXT.encode("latin-1")
    # the block's only cat is the final write: it gets 10 bytes out, as on a full disk
    env, copies, out = _convert(tmp_path, original, "latin1",
                                before='cat() { head -c 10 "$1"; return 1; }\n')
    assert env.read_bytes() == TEXT.encode("utf-8")[:10]
    (copy,) = copies
    assert copy.read_bytes() == original
    assert out.startswith("WRITE FAILED: docker/.env may be incomplete."), out
    assert f"cat docker/{copy.name} > docker/.env" in out
    assert "converted" not in out


def _even(data: bytes) -> bytes:
    """With an even length UTF-16 "succeeds" on any bytes."""
    return data if len(data) % 2 == 0 else data + b"\n"


@pytest.mark.parametrize("content, stated", [
    (_even(TEXT.encode("latin-1")), "utf-16"),      # exits 0, writes CJK
    (TEXT.encode("utf-16"), "latin1"),              # exits 0, keeps the NUL bytes
    (TEXT.encode("utf-16"), "cp1252"),
    (TEXT.encode("utf-32"), "utf-16"),              # exits 0, a NUL after every character
    # one Latin-1 line in a UTF-8 file: converting it all would mangle the rest
    (TEXT.encode("utf-8") + "X=\u00e9\n".encode("latin-1"), "latin1"),
    (TEXT.encode("latin-1"), "CHANGE-ME"),          # not filled in
], ids=["latin1-as-utf16", "utf16-as-latin1", "utf16-as-cp1252", "utf32-as-utf16",
        "mixed-as-latin1", "unset"])
def test_a_wrong_conversion_leaves_the_file_alone(tmp_path, content, stated):
    env, copies, out = _convert(tmp_path, content, stated)
    assert out.startswith("NOT converted"), out
    assert env.read_bytes() == content
    assert [c.read_bytes() for c in copies] == [content]
