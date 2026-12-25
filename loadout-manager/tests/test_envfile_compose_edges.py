"""compose_value() and env-file.sh on the names and trailing characters compose
takes (follow-up to #552). What compose reads was checked with
`docker compose config` (v5.8.1)."""
import subprocess
from pathlib import Path

import pytest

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
])
def test_values_are_trimmed_as_compose_trims(tmp_path, content, value):
    from api import envfile
    path = _file(tmp_path, content)
    assert envfile.compose_value(path, "K") == value
    assert envfile.read_env(path)["K"] == value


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
