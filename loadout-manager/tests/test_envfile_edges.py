"""api/envfile.py on a BOM, CRLF, quoted values over several lines and lines it
must not rewrite: the rules of scripts/lib/env-file.sh (#513).

All values are made up. How compose reads each case was checked with
`docker compose config --environment` (v5.8.1); this file does not run compose.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

# Import `api` only after conftest has stubbed NVML and Docker, whichever test
# of this file runs first in a worker.
pytestmark = pytest.mark.usefixtures("main_module")

SHELL_READER = Path(__file__).resolve().parents[2] / "scripts" / "lib" / "env-file.sh"
BOM = b"\xef\xbb\xbf"

BLOCK = (b'CERT="-----\n'
         b'K=inside\n'
         b'export OTHER=inside\n'
         b'-----"\n')


def _file(tmp_path, content: bytes) -> Path:
    path = tmp_path / ".env"
    path.write_bytes(content)
    return path


def _set(tmp_path, content: bytes, values) -> bytes:
    from api import envfile
    path = _file(tmp_path, content)
    envfile.set_env_values(path, values)
    return path.read_bytes()


# ── reading ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("content, expected", [
    (BOM + b"K=one\nB=2\n", {"K": "one", "B": "2"}),
    (BOM + b"export K=one\r\nB=2\r\n", {"K": "one", "B": "2"}),
    (BOM + b"# comment\nK=one\n", {"K": "one"}),
    (b"K=real\n" + BLOCK, {"K": "real", "CERT": '"-----'}),
    ((b"K=real\n" + BLOCK).replace(b"\n", b"\r\n"), {"K": "real", "CERT": '"-----'}),
    # an escaped quote does not end the value; either kind of quote
    (b'A="one \\"\nK=inside\nend"\nB=2\n', {"A": '"one \\"', "B": "2"}),
    (b"A='one \\'\nK=inside\nend'\nB=2\n", {"A": "'one \\'", "B": "2"}),
    # compose follows the value of `KEY: value` and of a dotted name too
    (b'a.b="x\nK=inside"\nB=2\n', {"a.b": '"x', "B": "2"}),
    (b'A: "x\nK=inside"\nB=2\n', {"B": "2"}),
    # opened after another value on its line
    (b'A="x" C="y\nK=inside"\nB=2\n', {"A": "x", "B": "2"}),
    # the closing line is part of the value, what follows it is read
    (b'A="x\ny" # c\nK=after\n', {"A": '"x', "K": "after"}),
    # never closed: hides nothing
    (b'A="x\nK=one\nB=\'y\nC=3\n', {"A": '"x', "K": "one", "B": "'y", "C": "3"}),
    # a second assignment on a line is not read, as in env-file.sh
    (b'A="x" K=y\n', {"A": "x"}),
])
def test_read_env(tmp_path, content, expected):
    from api import envfile
    assert envfile.read_env(_file(tmp_path, content)) == expected


@pytest.mark.skipif(not shutil.which("bash"), reason="bash not available")
@pytest.mark.parametrize("content", [
    BOM + b"K=one\r\n",
    b"K=real\n" + BLOCK,
    b'K=real\nA="one \\"\nK=inside\nend"\n',
    b'K=real\nA: "x\nK=inside"\n',
    b'K=real\nA="x" C="y\nK=inside"\n',
    b'A="x\ny"\nexport K=after\n',
    b'A="x\nK=one\n',
    b'K=one\nA="x" K=two\n',
    b'A="x\ny" K=two\n',
    b'A="x\ny" B="open\nK=one\n',
    b'A="x\nK=one\nB="y\nC=3\n',
])
def test_read_env_agrees_with_the_shell_reader(tmp_path, content):
    from api import envfile
    path = _file(tmp_path, content)
    shell = subprocess.run(
        ["bash", "-c", 'source "$1"; env_file_value "$2" K', "-", str(SHELL_READER), str(path)],
        capture_output=True, text=True, timeout=30, check=True)
    assert envfile.read_env(path).get("K", "") == shell.stdout


def test_multiline_values_sees_past_a_bom(tmp_path):
    from api import envfile
    path = _file(tmp_path, BOM + b'A_TOKEN="fake-line-1\r\nfake-line-2"\r\n')
    assert envfile.multiline_values(path) == [("A_TOKEN", "fake-line-1\nfake-line-2")]


# ── writing ─────────────────────────────────────────────────────────────────

def test_crlf_and_bom_are_kept(tmp_path):
    before = BOM + b"# c\r\nK=old\r\n  export B = 2\r\n\r\n"
    assert _set(tmp_path, before, {"K": "new", "B": "3", "N": "4"}) == (
        BOM + b"# c\r\nK=new\r\n  export B=3\r\n\r\nN=4\r\n")


@pytest.mark.parametrize("before, after", [
    (b"A=1", b"A=1\nK=new\n"),
    (b"A=1\r\nB=2", b"A=1\r\nB=2\r\nK=new\r\n"),
    (b"A=1\r\nB=2\r", b"A=1\r\nB=2\r\nK=new\r\n"),
    (b"A=1\n\n\n", b"A=1\n\n\nK=new\n"),
    (b"", b"K=new\n"),
    (BOM, BOM + b"K=new\n"),
    (b"K=old", b"K=new"),
])
def test_append_and_unterminated_last_line(tmp_path, before, after):
    assert _set(tmp_path, before, {"K": "new"}) == after


def test_a_line_inside_a_quoted_value_is_not_rewritten(tmp_path):
    before = b"K=old\n" + BLOCK + b"Z=1\n"
    assert _set(tmp_path, before, {"K": "new"}) == b"K=new\n" + BLOCK + b"Z=1\n"


def test_a_key_that_is_nowhere_is_appended_after_a_quoted_value(tmp_path):
    from api import envfile
    before = BLOCK + b"Z=1\n"
    assert _set(tmp_path, before, {"N": "new"}) == before + b"N=new\n"
    assert envfile.read_env(tmp_path / ".env")["N"] == "new"


def test_a_key_after_a_quoted_value_is_replaced_there(tmp_path):
    before = BLOCK + b"  export K=old # c\n"
    assert _set(tmp_path, before, {"K": "new"}) == BLOCK + b"  export K=new\n"


@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
def test_a_value_over_several_lines_is_replaced_as_a_whole(tmp_path, eol):
    before = b'A=1\nK="x\nB=inside\ny" # c\nK="p\nq"\nZ=1\n'.replace(b"\n", eol)
    assert _set(tmp_path, before, {"K": "new"}) == (
        b"A=1\nK=new\nK=new\nZ=1\n".replace(b"\n", eol))


def test_a_second_assignment_superseded_by_a_later_line_is_left_alone(tmp_path):
    before = b'A="x" K=hidden\nK=old\n'
    assert _set(tmp_path, before, {"K": "new"}) == b'A="x" K=hidden\nK=new\n'


def test_appending_after_a_second_assignment_takes_effect(tmp_path):
    """Compose takes the appended line, so nothing has to be rewritten."""
    before = b'A="x" K=hidden\n'
    assert _set(tmp_path, before, {"K": "new"}) == before + b"K=new\n"


@pytest.mark.parametrize("before", [
    # rewriting the line would drop the other assignment
    b'K="x" B=fake-pw\n',
    b'K="x\ny" B=fake-pw\n',
    # rewriting the earlier line would change nothing
    b'K=old\nA="x" K=fake-pw\n',
    b'K=old\nA="x\ny" K=fake-pw\n',
    b"K=old\nK: fake-pw\n",
    # compose rejects the file, and a quote in a new value could close it
    b'K="fake-pw\nB=2\n',
    b"K=old\nA='fake-pw\n",
    # a forgotten closing quote that a later opening quote closes: compose
    # rejects what follows it
    b'N_NOTE="x\nK="fake-pw"\n',
    b"N_NOTE='x\n# old\nB='fake-pw'\nZ=1\n",
    b'A="fake-pw" b c\n',
    b'A="fake-pw",\n',
    b'A="x\ny" =fake-pw\n',
    # compose accepts these, but the key is only inside the value
    b'N_NOTE="x\nK="\nZ=1\n',
    b'N_NOTE="x\nK=fake-pw\nend"\n',
    b'N_NOTE="x\n  export\tK=fake-pw"\n',
    # a bare `export` with a line break after it, also just before the last line
    b"export\nA=fake-pw",
])
def test_refuses_without_writing_or_naming_a_value(tmp_path, before):
    from api import envfile
    path = _file(tmp_path, before)
    with pytest.raises(envfile.EnvFileError) as e:
        envfile.set_env_values(path, {"N": "1", "K": "new"})
    assert path.read_bytes() == before
    assert "line " in str(e.value) and "fake-pw" not in str(e.value)
    with pytest.raises(envfile.EnvFileError):
        envfile.check_env_values(path, ["K"])


@pytest.mark.parametrize("rest", [
    b"", b" ", b" # c", b"# c", b"junk", b" junk", b"B=1", b" B: 1", b" export B=1", b" export B",
    b" a[0]=1", b" a.b-c", b"\r", b" 1"])
def test_what_compose_accepts_after_a_closing_quote_is_not_refused(tmp_path, rest):
    before = b'A="x"' + rest + b"\nK=old\n"
    assert _set(tmp_path, before, {"K": "new"}) == b'A="x"' + rest + b"\nK=new\n"


@pytest.mark.parametrize("name", [b"a[0]", b"1N", b"-n", b".n", b"[b]"])
def test_a_line_inside_the_quoted_value_of_any_name_is_left(tmp_path, name):
    block = name + b'="x\nK=inner\n"\n'
    assert _set(tmp_path, block + b"K=old\n", {"K": "new"}) == block + b"K=new\n"


@pytest.mark.parametrize("content", [
    BOM + b"export\tK=one\n", b"  export \t K = one\r\n", b"export\t\tK='one'\n"])
def test_export_followed_by_any_blank(tmp_path, content):
    from api import envfile
    assert envfile.read_env(_file(tmp_path, content)) == {"K": "one"}


@pytest.mark.parametrize("value", [
    '"fake-pw', "'fake-pw", '"fake-pw\\"', '"fake-pw" B=2', "fake-pw\nB=2", "fake-pw\r"])
def test_refuses_a_value_that_would_damage_the_file(tmp_path, value):
    from api import envfile
    path = _file(tmp_path, b"K=old\n")
    with pytest.raises(envfile.EnvValueError) as e:
        envfile.set_env_values(path, {"K": value})
    assert path.read_bytes() == b"K=old\n"
    assert "fake-pw" not in str(e.value)


@pytest.mark.parametrize("value", [
    "", '"quoted value"', "'it is'", "don't", 'a"b', '"a \\" b"', "a b=c", "#x"])
def test_accepts_ordinary_values(tmp_path, value):
    assert _set(tmp_path, b"K=old\n", {"K": value}) == f"K={value}\n".encode()


def test_restore_keeps_line_endings_and_bom(tmp_path):
    from api import envfile
    before = BOM + b"A=1\r\n"
    path = _file(tmp_path, before)
    content = envfile.read_text(path)
    path.write_bytes(b"damaged")
    assert envfile.restore(path, content) is True
    assert path.read_bytes() == before


def test_the_file_mode_is_kept(tmp_path):
    from api import envfile
    path = _file(tmp_path, b"K=old\n")
    path.chmod(0o600)
    inode = path.stat().st_ino
    envfile.set_env_values(path, {"K": "new"})
    assert (path.stat().st_mode & 0o777, path.stat().st_ino) == (0o600, inode)


# ── callers ─────────────────────────────────────────────────────────────────

def _rotate(api, content: bytes):
    api.env_file.write_bytes(content)
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    return api.client.post("/api/secrets/LANGFUSE_DB_PASSWORD/rotate")


def _ran(api):
    """The commands a rotation ran, but for the read-only question whether the
    daemon answers, which it asks before it looks at any key."""
    return [argv for argv, _ in api.exec.procs if argv[:2] != ["docker", "version"]]


@pytest.mark.parametrize("content", [
    b'LANGFUSE_DB_PASSWORD=stale\nA="x" LANGFUSE_DB_PASSWORD=live\n',
    b'LANGFUSE_DB_PASSWORD="live" B=2\n',
    b'LANGFUSE_DB_PASSWORD=live\nA="open\n',
    # a forgotten closing quote: the key is swallowed, or not
    b'NOTE="x\nLANGFUSE_DB_PASSWORD="fake-pw"\n',
    b'NOTE="x\nLANGFUSE_DB_PASSWORD="\n',
    b'LANGFUSE_DB_PASSWORD=live\nNOTE="x\nA="fake-pw"\n',
    # the old value could not be read back to restore it
    b'A="x" LANGFUSE_DB_PASSWORD=live\n',
    b"LANGFUSE_DB_PASSWORD: live\n",
    b'LANGFUSE_DB_PASSWORD="li\nve"\n',
])
def test_rotation_refuses_before_any_role_changes(api, content):
    r = _rotate(api, content)
    assert r.status_code == 409
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_ENV_UNSAFE
    assert api.env_file.read_bytes() == content
    assert _ran(api) == []            # no psql, no compose


def test_rotation_of_an_export_tab_line_can_be_rolled_back(api, monkeypatch):
    before = b"export\tLANGFUSE_DB_PASSWORD=live-old\n"

    def boom(path, values):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(api.secrets, "set_env_values", boom)
    r = _rotate(api, before)
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_ROLLED_BACK
    assert "PASSWORD 'live-old';" in [p.input for a, p in api.exec.procs if "psql" in a][-1]


@pytest.mark.parametrize("content", [
    # forgotten closing quotes, which a later opening quote closes: compose
    # rejects the file and quotes the line
    'NOTE="hello\nDB_PASSWORD="hunterFAKE123"\n',
    "GREETING='it is\nAPI_TOKEN='hunterFAKE123'\n",
    'A_NOTE="x\n# old\nSMTP_PASSWORD="hunterFAKE123"\nZ=1\n',
    # never closed
    'DB_PASSWORD=hunterFAKE123\nNOTE="hello\n',
    # inside a value compose accepts
    'CFG="\nDB_PASSWORD=hunterFAKE123\n"\n',
    'CFG="\n  export\tDB_PASSWORD=hunterFAKE123\n"\n',
    # superseded, and line endings compose does not split on
    "DB_PASSWORD=hunterFAKE123\nDB_PASSWORD=other-value\n",
    "A=1\rDB_PASSWORD=hunterFAKE123\r",
])
def test_every_secret_line_of_the_file_is_redacted(api, content):
    api.env_file.write_bytes(content.encode())
    assert "hunterFAKE123" not in api.secrets.redact("login failed for hunterFAKE123")
    line = 'line 2: unexpected character in variable name "hunterFAKE123\\""'
    assert "hunterFAKE123" not in api.secrets.redact(line)


def test_rotation_rollback_keeps_crlf_and_bom(api, monkeypatch):
    before = BOM + b"LANGFUSE_DB_PASSWORD=live\r\n"

    def damage(path, values):
        path.write_text("broken")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(api.secrets, "set_env_values", damage)
    r = _rotate(api, before)
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_ROLLED_BACK
    assert api.env_file.read_bytes() == before


def test_patch_config_reports_a_refusal(api):
    api.env_file.write_text('WANDB_API_KEY="x" B=fake-pw\n')
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "c"})
    assert r.status_code == 409 and "line 1" in r.json()["detail"]["message"]
    assert "fake-pw" not in r.text
    api.env_file.write_text("WANDB_API_KEY=a\n")
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": '"fake-pw'})
    assert r.status_code == 400 and "fake-pw" not in r.text
    assert api.env_file.read_text() == "WANDB_API_KEY=a\n"


@pytest.mark.parametrize("url", ["/api/setup/generate-secrets", "/api/setup/network"])
def test_setup_reports_a_refusal(api, monkeypatch, url):
    monkeypatch.setattr(api.setup, "_wireguard_keypair", lambda: ("private", "public"))
    api.env_file.write_text('A="fake-pw\n')
    r = api.client.post(url)
    assert r.status_code == 409 and "A is never closed" in r.json()["detail"]["message"]
    assert "fake-pw" not in r.text
    assert api.env_file.read_text() == 'A="fake-pw\n'


# ── lines compose cannot read (#521 review) ─────────────────────────────────
# What compose rejects and accepts here was checked with
# `docker compose config` (v5.8.1).

@pytest.mark.parametrize("line", [
    b"foo bar=fake-pw", b"foo fake-pw", b'fake-pw"', b"fake-pw!", b"FOO # fake-pw", b"=fake-pw",
    b": fake-pw", b"- N=fake-pw", b'"N"=fake-pw', b"a/b=fake-pw", b"export export N=fake-pw",
    b"export ", b"export\r"])
@pytest.mark.parametrize("ending", [b"\n", b""], ids=["newline", "end of file"])
def test_refuses_a_line_compose_cannot_read(tmp_path, line, ending):
    from api import envfile
    before = b"K=old\n" + line + ending
    path = _file(tmp_path, before)
    with pytest.raises(envfile.EnvFileError) as e:
        envfile.set_env_values(path, {"K": "new"})
    assert "line 2: compose cannot read" in str(e.value) and "fake-pw" not in str(e.value)
    assert path.read_bytes() == before
    with pytest.raises(envfile.EnvFileError):
        envfile.check_env_values(path, ["K"])


@pytest.mark.parametrize("line", [
    b"N=${", b"N=${}", b"N=${B", b'N="${B"', b"N=${B C}", b"N=${1}", b"N=${B.C}", b"N=${B:x}",
    b"N=${B:-x", b"N= # ${", b'N="x" M=${', b"N: ${", b'N="x\n${\n"'])
def test_refuses_a_value_with_a_reference_compose_cannot_read(tmp_path, line):
    from api import envfile
    before = b"K=old\n" + line + b"\n"
    path = _file(tmp_path, before)
    with pytest.raises(envfile.EnvFileError) as e:
        envfile.set_env_values(path, {"K": "new"})
    assert "line 2: the value of " in str(e.value) and path.read_bytes() == before


@pytest.mark.parametrize("line", [
    b"", b"  \t", b"\xc2\xa0", b"# foo bar", b"  # ${", b"N", b"N  ", b"export N", b"export=1",
    b"export", b"[section]", b"a.b-c[0]=2", b"1N=2", b"N\tM=1", b"N =1", b"N: 1", b"\xc3\xa9=1",
    b"N=a b c!", b"N=$", b"N=a$", b"N=$}", b"N=${B}", b"N=${B:-}", b"N=${B:-${C}}", b"N=${B?}",
    b"N=${B:+x y}", b"N=x # ${", b'N="x" # ${', b"N='${'", b'N="\\${"', b"N=$${", b'N="$${"',
    b'1N="x\ny z!"', b'a[0]="x\ny z!"'])
def test_what_compose_reads_is_not_refused(tmp_path, line):
    before = b"K=old\n" + line
    after = _set(tmp_path, before, {"K": "new"})
    assert after == b"K=new\n" + line


@pytest.mark.parametrize("value", ["fake-pw${", "${fake.pw}"])
def test_refuses_a_new_value_compose_cannot_read(tmp_path, value):
    from api import envfile
    path = _file(tmp_path, b"K=old\n")
    with pytest.raises(envfile.EnvValueError) as e:
        envfile.set_env_values(path, {"K": value})
    assert "fake-pw" not in str(e.value) and path.read_bytes() == b"K=old\n"


@pytest.mark.parametrize("line", [b"foo bar=fake-pw\n", b'fake-pw"\n', b"A=${\n"])
def test_rotation_and_config_refuse_a_file_with_such_a_line(api, line):
    content = b"LANGFUSE_DB_PASSWORD=live\nWANDB_API_KEY=a\n" + line
    r = _rotate(api, content)
    assert r.status_code == 409
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_ENV_UNSAFE
    assert _ran(api) == []
    r = api.client.patch("/api/config/WANDB_API_KEY", json={"value": "c"})
    assert r.status_code == 409 and "line 3" in r.json()["detail"]["message"]
    assert "fake-pw" not in r.text and api.env_file.read_bytes() == content


# ── a current value that refers to a variable (#521 review) ─────────────────

@pytest.mark.parametrize("value", [
    b"${OTHER}", b"$OTHER", b'"a${OTHER}"', b"fake$pw", b"${OTHER:-fake-pw}", b"a\\$OTHER",
    b'"\\\\$OTHER"', b"${OTHER} # c", b"$$$OTHER"])
def test_rotation_refuses_a_database_password_it_could_not_put_back(api, value):
    content = b"OTHER=fake-pw\nLANGFUSE_DB_PASSWORD=" + value + b"\n"
    r = _rotate(api, content)
    assert r.status_code == 409
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_ENV_REFERENCE
    assert "fake" not in r.text
    assert api.env_file.read_bytes() == content
    assert _ran(api) == []            # no psql, no compose


@pytest.mark.parametrize("value, password", [
    (b"'a$OTHER'", "a$OTHER"), (b"pa$$word", "pa$word"), (b'"a\\$OTHER"', "a$OTHER"),
    (b"end$", "end$"), (b"a$1", "a$1"), (b"live # $OTHER", "live")])
def test_a_literal_dollar_is_rotated_and_rolled_back_as_compose_reads_it(
        api, monkeypatch, value, password):
    def boom(path, values):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(api.secrets, "set_env_values", boom)
    r = _rotate(api, b"LANGFUSE_DB_PASSWORD=" + value + b"\n")
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_ROLLED_BACK
    assert f"PASSWORD '{password}';" in [p.input for a, p in api.exec.procs if "psql" in a][-1]


def test_the_assignment_compose_takes_is_the_one_checked(api):
    content = b"LANGFUSE_DB_PASSWORD=$OLD\nLANGFUSE_DB_PASSWORD=live\n"
    assert _rotate(api, content).status_code == 200


def test_a_reference_in_a_value_no_role_holds_is_rotated(api):
    api.env_file.write_text("A=x\nMINIO_ROOT_PASSWORD=${A}\n")
    r = api.client.post("/api/secrets/MINIO_ROOT_PASSWORD/rotate")
    assert r.status_code == 200 and r.json()["status"] == "rotated"


def test_rotate_all_reports_the_reference_and_rotates_the_rest(api):
    api.exec.on(lambda a: a[:3] == ["docker", "container", "inspect"], lines=["true"])
    api.env_file.write_text("LANGFUSE_DB_PASSWORD=${A}\nMINIO_ROOT_PASSWORD=minio-old\n")
    body = api.client.post("/api/secrets/rotate-all").json()
    assert body["rotated"] == ["MINIO_ROOT_PASSWORD"] and body["status"] == "partial"
    assert body["failed"] == [{"key": "LANGFUSE_DB_PASSWORD",
                               "detail": api.secrets.ROTATION_ENV_REFERENCE}]
    assert "LANGFUSE_DB_PASSWORD=${A}\n" in api.env_file.read_text()


# ── escapes only compose resolves (#531 review) ─────────────────────────────

@pytest.mark.parametrize("value", [
    rb'"fake\apw"', rb'"fake\bpw"', rb'"fake\fpw"', rb'"fake\vpw"', rb'"fake\0101pw"',
    rb'"fake\\\apw" # c'])
def test_rotation_refuses_a_database_password_with_such_an_escape(api, value):
    content = b"LANGFUSE_DB_PASSWORD=" + value + b"\n"
    r = _rotate(api, content)
    assert r.status_code == 409
    assert r.json()["detail"]["message"] == api.secrets.ROTATION_ENV_ESCAPE
    assert "fake" not in r.text
    assert api.env_file.read_bytes() == content
    assert _ran(api) == []


@pytest.mark.parametrize("value", [
    rb"fake\apw", rb"'fake\apw'", rb'"fake\\apw"', rb'"fake\tpw"', rb'"fake\xpw"'])
def test_an_escape_read_as_compose_reads_it_is_rotated(api, value):
    assert _rotate(api, b"LANGFUSE_DB_PASSWORD=" + value + b"\n").status_code == 200


@pytest.mark.parametrize("value", ["$OTHER", "${OTHER}", "${OTHER:-x}/y"])
def test_a_reference_compose_can_read_is_written(tmp_path, value):
    assert _set(tmp_path, b"K=old\n", {"K": value}) == f"K={value}\n".encode()


def test_a_value_over_several_lines_is_found_after_a_quoted_one(tmp_path):
    """For redaction (#454): a quoted value on one line must not hide the next one
    that runs over several."""
    from api import envfile
    path = _file(tmp_path, b'A="x"\nCERT="\nfake-key-line\n"\n')
    assert ("CERT", "fake-key-line") in envfile.multiline_values(path)
    assert {key for key, _ in envfile.multiline_values(path)} == {"CERT"}


def test_a_reference_is_named_by_its_line_not_its_text(tmp_path):
    """The answer goes into refusals, which must not quote the line."""
    from api import envfile
    path = _file(tmp_path, b"# one\nK=fake-pw-$OTHER\n")
    assert envfile.reference_line(path, "K") == 2
    assert envfile.reference_line(path, "OTHER") is None


@pytest.mark.parametrize("name", ["PATH", "HOME", "DOCKER_HOST", "COMPOSE_PROJECT_NAME"])
def test_compose_keeps_the_docker_clients_own_variables(tmp_path, monkeypatch, name):
    from api import envfile
    monkeypatch.setenv(name, "/from/the/process")
    monkeypatch.setenv("KOVATI_EDGE_SETTING", "old")
    path = _file(tmp_path, f"{name}=/from/the/file\nKOVATI_EDGE_SETTING=new\n".encode())
    env = envfile.compose_environment(path)
    assert env[name] == "/from/the/process" and "KOVATI_EDGE_SETTING" not in env
