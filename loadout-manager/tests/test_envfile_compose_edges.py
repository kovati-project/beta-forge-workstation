"""compose_value() and env-file.sh on the names and trailing characters compose
takes (follow-up to #552). What compose reads was checked with
`docker compose config` (v5.8.1)."""
import subprocess
from pathlib import Path

import pytest
from linear_time import SHRINK, assert_linear

LIB = Path(__file__).resolve().parents[2] / "scripts" / "lib" / "env-file.sh"


def _file(tmp_path: Path, content: str) -> Path:
    path = tmp_path / ".env"
    path.write_bytes(content.encode())
    return path


def _shell(path: Path, key: str) -> str:
    """"line:value" env_file_compose reports, else "unset"."""
    script = ('source "$1"; if env_file_compose "$2" "$3"; then '
              'printf "%s:%s" "$ENV_FILE_LINE" "$ENV_FILE_VALUE"; else printf unset; fi')
    return subprocess.run(["bash", "-c", script, "_", str(LIB), str(path), key],
                          capture_output=True, text=True, check=True,
                          env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}).stdout


# (file, what compose reads for K; None where it is not set)
@pytest.mark.parametrize("content, value", [
    ("K=x\n\u00e9=''K=\n", ""),
    ('\u00e9="\nK=z"\n', None),
    ('\u00b2="\nK=z"\n', None),
    ("A\tB=''K=z\n", "z"),
    ("A\vB=''K=z\n", "z"),
    ("A\xa0B=''K=z\n", "z"),
    ("A\x85B=''K=z\n", "z"),
    ("export\tA\tB=''K=z\n", "z"),
    ("\u00e9\t\u00fc=''K=z\n", "z"),
    ('A\xa0="\nK=in\n"\n', None),
    ('A=\xa0"\nK=in\n"\n', None),
    ('A=\x85"\nK=in\n"\n', None),
    ('export \u00e9="\nK=in\n"\nK=out\n', "out"),
])
def test_names_compose_takes(tmp_path, content, value):
    from api import envfile
    path = _file(tmp_path, content)
    assert envfile.compose_value(path, "K") == value
    shell = _shell(path, "K")
    assert (shell.partition(":")[2] if value else shell) == (value or "unset")
    # the two shell-side readers group the lines alike
    plain = subprocess.run(
        ["bash", "-c", 'source "$1"; env_file_value "$2" K', "_", str(LIB), str(path)],
        capture_output=True, text=True, check=True).stdout
    assert envfile.shell_value(path, "K") == plain


# Checked with `docker compose config`, v5.8.1.
@pytest.mark.parametrize("line, value", [
    ("export\vK=2", "1"), ("export \vK=2", "2"), ("export\t\vK=2", "2"), ("export\fK=2", "2"),
])
def test_a_vertical_tab_right_after_export_is_part_of_the_name(tmp_path, line, value):
    from api import envfile
    path = _file(tmp_path, f"K=1\n{line}\n")
    assert envfile.compose_value(path, "K") == envfile.read_env(path)["K"] == value
    plain = subprocess.run(
        ["bash", "-c", 'source "$1"; env_file_value "$2" K', "_", str(LIB), str(path)],
        capture_output=True, text=True, check=True).stdout
    assert plain == envfile.shell_value(path, "K") == value
    assert _shell(path, "K").partition(":")[2] == value


@pytest.mark.parametrize("content, value", [
    ("K=new\x1c\n", "new\x1c"),
    ("K=new\x1f \t\n", "new\x1f"),
    ("K=\x1c\n", "\x1c"),
    ("K=\x1cv\n", "\x1cv"),
    ("K=new\x1c # c\n", "new\x1c"),
    ("K=new\x85\n", "new"),
    ("K=new\xa0\n", "new"),
    ("K=new\u2003\n", "new"),
    ("K=\xa0v\n", "v"),
    ("K=\u2003v\n", "\u2003v"),
    ("K=a\u2028#c\n", "a\u2028#c"),
    ("K=new\r\n", "new"),
    ("\xa0K=v\n", "v"),
    ("\u2003K=v\n", "v"),
    ("K\xa0=v\n", "v"),
    ("K\x85=v\n", "v"),
    ("\x85K=v\n", "v"),
    ("K=\xa0'v'\n", "v"),
    ("export \xa0K\x85\xa0=\x85v\u3000\n", "v"),
    ("\u1680\u200a\u202f\u205f\u3000K=v\u2028\u2029\u1680\n", "v"),
])
def test_values_are_trimmed_as_compose_trims(tmp_path, content, value):
    from api import envfile
    path = _file(tmp_path, content)
    assert envfile.compose_value(path, "K") == value
    assert envfile.read_env(path)["K"] == value
    plain = subprocess.run(
        ["bash", "-c", 'source "$1"; env_file_value "$2" K', "_", str(LIB), str(path)],
        capture_output=True, check=True, env={"PATH": "/usr/bin:/bin"}).stdout.decode()
    assert plain == envfile.shell_value(path, "K") == value
    assert _shell(path, "K").partition(":")[2] == value


@pytest.mark.parametrize("line", ["\u3000=x", "\u202f:", "\u3000\u202f\f\xa0=x", "\xa0: y"])
def test_leading_space_is_no_name_for_either_reader(tmp_path, line):
    from api import envfile
    path = _file(tmp_path, line + "\n")
    names = subprocess.run(
        ["bash", "-c", 'source "$1"; env_file_names "$2"', "_", str(LIB), str(path)],
        capture_output=True, check=True, env={"PATH": "/usr/bin:/bin"}).stdout
    bytes_read = path.read_bytes().decode("latin-1").split("\n")[:-1]
    assert names == b""
    assert envfile._entries(bytes_read, envfile._ASSIGN_BYTES).entries[0].names == ()


@pytest.mark.parametrize("line", [
    "K\xa0=old", "\xa0K=old", "K\x85=old", "\u2003export \xa0K=old"])
def test_a_key_with_such_a_space_is_rewritten_in_place(tmp_path, line):
    from api import envfile
    path = _file(tmp_path, f"A=1\n{line}\nB=2\n")
    envfile.set_env_values(path, {"K": "new"})
    assert envfile.compose_value(path, "K") == "new"
    assert path.read_bytes().count(b"K") == 1
    assert _shell(path, "K") == "2:new"


# compose reads a file that ends in `export` without a line break, and rejects it
# ("key cannot be empty") once one follows
@pytest.mark.parametrize("before, after", [
    ("A=1\nexport", "A=1\nK=new\nL=2\n"),
    ("A=1\r\n  export", "A=1\r\nK=new\r\nL=2\r\n"),
    ("A=1\n\xa0\u3000export", "A=1\nK=new\nL=2\n"),
    ("export", "K=new\nL=2\n"),
    ("\ufeffexport", "\ufeffK=new\nL=2\n"),
    ("A=my export", "A=my export\nK=new\nL=2\n"),
    ("A=1\n# export", "A=1\n# export\nK=new\nL=2\n"),
    ("A=1\nexport B", "A=1\nexport B\nK=new\nL=2\n"),
])
def test_a_bare_export_at_the_end_is_dropped_when_a_line_is_added(tmp_path, before, after):
    from api import envfile
    path = _file(tmp_path, before)
    envfile.set_env_values(path, {"K": "new", "L": "2"})
    assert path.read_bytes() == after.encode()


def test_a_bare_export_at_the_end_stays_when_no_line_is_added(tmp_path):
    from api import envfile
    path = _file(tmp_path, "K=old\nexport")
    envfile.set_env_values(path, {"K": "new"})
    assert path.read_bytes() == b"K=new\nexport"


@pytest.mark.parametrize("line, quoted", [
    ("DB_PASSWORD=\u2003fakesecret", ["fakesecret", "\u2003fakesecret"]),
    ("DB_PASSWORD=fakesecret\x1c", ["fakesecret", "fakesecret\x1c"]),
    ("DB_PASSWORD=\x1cfakesecret # c", ["fakesecret", "\x1cfakesecret"]),
    ('DB_PASSWORD="\u2003fakesecret\u2003"', ["fakesecret", "\u2003fakesecret\u2003"]),
    ('DB_PASSWORD="\u2003fake\\"secret"', ['fake"secret', 'fake\\"secret']),
    ("DB_PASSWORD=\u2003fake$$secret", ["fake$secret", "fake$$secret"]),
    ('DB_PASSWORD="\u2003fakesecret\nsecond-line\u2003"', ["fakesecret", "second-line"]),
])
def test_no_form_of_a_value_is_left_unredacted(api, line, quoted):
    api.env_file.write_text(line + "\n")
    for text in quoted:
        shown = api.secrets.redact(f"login failed for {text} (retry)")
        assert "secret" not in shown and "second-line" not in shown, repr(shown)


def test_a_value_of_spaces_redacts_nothing(api):
    api.env_file.write_text("DB_PASSWORD=      \nAPI_TOKEN=\u2003\u2003\u2003\u2003\n")
    assert api.secrets.redact("a      b") == "a      b"


@pytest.mark.parametrize("line", [
    "export \xa0N=1", "A\tB\xa0=1", "\u00e9\t\u00fc=1", "N=1\x1c"])
def test_a_line_compose_reads_is_not_refused(tmp_path, line):
    from api import envfile
    path = _file(tmp_path, f"K=old\n{line}\n")
    envfile.set_env_values(path, {"K": "new"})
    assert path.read_bytes() == f"K=new\n{line}\n".encode()


@pytest.mark.parametrize("line", ["\x1cN=1", "A\u2003B=1", "A\x1cB=1", "N\x1c=1"])
def test_a_name_compose_rejects_is_refused(tmp_path, line):
    from api import envfile
    path = _file(tmp_path, f"K=old\n{line}\n")
    with pytest.raises(envfile.EnvFileError):
        envfile.set_env_values(path, {"K": "new"})


@pytest.mark.parametrize("body, resolved", [
    ("fake-first\\\nfake-second", "fake-first\\\nfake-second"),
    ('fake\\"q\\\nfake-second', 'fake"q\\\nfake-second'),
])
def test_both_forms_of_a_multiline_value_are_redacted(api, body, resolved):
    from api import envfile
    api.env_file.write_text(f'DB_PASSWORD="{body}"\n')
    forms = [value for key, value in envfile.multiline_values(api.env_file)]
    assert forms == list(dict.fromkeys((resolved, body)))
    for form in (body, resolved):
        for line in form.split("\n"):
            assert line not in api.secrets.redact(f"unexpected character in: {line}")


_N = 100_000


def _pathological(n):
    """Lines on which a pattern with two ways to take the same characters needs
    minutes, each with ``n`` of them."""
    return {
        **{f"export, {name}": f"export{space}" + space * n + "!"
           for name, space in [("spaces", " "), ("tabs", "\t")]},
        "export, non-breaking spaces": "export " + "\xa0" * n + "!",
        "export, then a key": "export " + " " * n + "K" + " " * n + "!",
        "export after a quote": "K='x' export " + " " * n + "!",
        **{f"a run of U+{ord(c):04X} {where}": before + c * n + "!"
           for c in (" ", "\t", "\xa0", "\x85", "\u3000")
           for where, before in [("first", ""), ("in a name", "K"), ("in a value", "K=a"),
                                 ("after =", "K="), ("after a quote", "K='x'")]},
        "a long name": "a" * n + "!",
        "a name with many tabs": "a\t" * (n // 2) + "!",
    }


@pytest.mark.parametrize("name", _pathological(0))
def test_a_long_line_is_read_in_linear_time(tmp_path, name):
    from api import envfile
    calls = [
        envfile.read_env, lambda p: envfile.shell_value(p, "K"),
        lambda p: envfile._updated(envfile.read_text(p), {"K": "new"}),
        lambda p: envfile.check_env_values(p, ["K"]), lambda p: envfile.compose_value(p, "K"),
        lambda p: envfile.reference_line(p, "K"), lambda p: envfile.escape_line(p, "K"),
        envfile.every_assignment, envfile.multiline_values]

    def file_of(n):
        (tmp_path / str(n)).mkdir()
        return _file(tmp_path / str(n), _pathological(n)[name] + "\n")

    full, short = file_of(_N), file_of(_N // SHRINK)
    for number, call in enumerate(calls):
        def run(path, call=call):
            try:
                call(path)
            except envfile.EnvFileError:
                pass
        assert_linear(run, full, short, f"call {number}:")
