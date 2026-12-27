"""
DISABLED_SERVICES (#385) binds the API too.

Only the host scripts read it, so once a service had a SERVICE_MAP entry the UI
could start (and create) what the host had opted out of, OpenHands with the
Docker socket included. Starting is refused (409); stopping is not.
"""

import os
import random
import re
import subprocess
from pathlib import Path

import pytest

from test_no_fabricated_data import dk  # noqa: F401
from test_service_gates_and_storage_delete import (FakeContainer, start, stop,  # noqa: F401
                                                   svc)
from test_stack_rollback import (_healthy_rollback, _labels, _record, _rollback, _runs,  # noqa: F401
                                 stack)

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts" / "lib" / "optional-services.sh"

OPTIONAL = ["langfuse", "label-studio", "mcp-filesystem", "mcp-fetch", "mcp-browser", "openhands"]


@pytest.fixture
def secrets_set(svc):
    """docker/.env with every secret a start asks for; returns a function that
    appends lines to it."""
    path = svc.mod._ENV_FILE
    path.write_text(path.read_text() + "LANGFUSE_DB_PASSWORD=x\nLANGFUSE_NEXTAUTH_SECRET=x\n"
                                       "LABEL_STUDIO_PASSWORD=x\n")

    def add(*lines):
        path.write_text(path.read_text() + "".join(f"{line}\n" for line in lines))
    return add


# ── parsing ──────────────────────────────────────────────────────────────────

def _names(value):
    """_read_disabled_services' handling of a value, as a sorted list."""
    return sorted(re.sub("[\r\"']", "", value.split("#", 1)[0]).replace(",", " ").split())


def _shell(paths):
    """[(env_file_value of DISABLED_SERVICES, the names the host scripts list)]"""
    script = ('''source "$1"; shift
for f; do
    env_file_value "$f" DISABLED_SERVICES; printf '\\0'
    DISABLED_SERVICES_ENV_FILE=$f _read_disabled_services; printf '\\0'
done''')
    environ = {k: v for k, v in os.environ.items() if k != "DISABLED_SERVICES"}
    environ["DISABLED_SERVICES_ENV_FILE"] = os.devnull      # sourcing LIB reads one
    # Popen, not run(): the harness replaces subprocess.run with a fake
    bash = subprocess.Popen(["bash", "-c", script, "-", str(LIB), *map(str, paths)],
                            stdout=subprocess.PIPE, env=environ)
    out, _ = bash.communicate(timeout=120)
    assert bash.returncode == 0
    fields = out.decode("utf-8", errors="replace").split("\0")[:-1]
    assert len(fields) == 2 * len(paths)
    return [(value, sorted(names.split())) for value, names in zip(fields[::2], fields[1::2])]


def _assert_readers_agree(path, value, names):
    """The API's reader, and compose's read_env where its value rules are the
    shell's, against what the shell printed for ``path``."""
    from api import envfile
    from api.optional_services import disabled_services
    data = path.read_bytes()
    assert envfile.shell_value(path, "DISABLED_SERVICES") == value, data
    assert sorted(disabled_services(path)) == names, data
    # read_env resolves escapes and `$$`, strips more than ASCII space, keeps NULs and
    # wants UTF-8
    if (data.removeprefix(b"\xef\xbb\xbf").isascii() and b"\0" not in data
            and "\\" not in value and "$$" not in value):
        assert _names(envfile.read_env(path).get("DISABLED_SERVICES", "")) == names, data


@pytest.mark.parametrize("text,expected", [
    ("", []),
    ("OTHER=openhands\n", []),
    ("#DISABLED_SERVICES=openhands\n", []),
    ("DISABLED_SERVICES=\n", []),
    ("DISABLED_SERVICES=openhands\n", ["openhands"]),
    ("DISABLED_SERVICES=openhands,label-studio\n", ["label-studio", "openhands"]),
    ("DISABLED_SERVICES=openhands label-studio\n", ["label-studio", "openhands"]),
    ("DISABLED_SERVICES=openhands, ,label-studio,\n", ["label-studio", "openhands"]),
    ("DISABLED_SERVICES=openhands\tlabel-studio\n", ["label-studio", "openhands"]),
    ('DISABLED_SERVICES="openhands, label-studio"\n', ["label-studio", "openhands"]),
    ("DISABLED_SERVICES='openhands label-studio'  # not here\n", ["label-studio", "openhands"]),
    ('DISABLED_SERVICES="openhands" label-studio\n', ["openhands"]),
    ('DISABLED_SERVICES=openhands, "label-studio"\n', ["label-studio", "openhands"]),
    ('DISABLED_SERVICES="openhands\n', ["openhands"]),
    ("DISABLED_SERVICES=openhands # label-studio\n", ["openhands"]),
    ("DISABLED_SERVICES=openhands#label-studio\n", ["openhands"]),
    ('DISABLED_SERVICES="openhands # label-studio"\n', ["openhands"]),
    ("DISABLED_SERVICES= # openhands\n", []),
    ("DISABLED_SERVICES=openhands\r\n", ["openhands"]),
    ("export DISABLED_SERVICES=openhands\n", ["openhands"]),
    ("export\tDISABLED_SERVICES=openhands\n", ["openhands"]),
    ("  DISABLED_SERVICES = openhands\n", ["openhands"]),
    ("DISABLED_SERVICES=openhands\nDISABLED_SERVICES=label-studio\n", ["label-studio"]),
    ("DISABLED_SERVICES=openhands\nDISABLED_SERVICES=\n", []),
    ("NOTE=caf\udce9\nDISABLED_SERVICES=openhands\n", ["openhands"]),   # not UTF-8 elsewhere
    ("\ufeffDISABLED_SERVICES=openhands\n", ["openhands"]),
    # a line inside another key's quoted value over several lines is no assignment
    ('NOTE="a\nDISABLED_SERVICES=openhands\n"\n', []),
    ('DISABLED_SERVICES=openhands\nNOTE="a\nDISABLED_SERVICES=\nb"\n', ["openhands"]),
    ("NOTE='a\nDISABLED_SERVICES=openhands\n'\nDISABLED_SERVICES=label-studio\n", ["label-studio"]),
    ('NOTE="a \\" b\nDISABLED_SERVICES=openhands\n"\n', []),
    ('note.x: "a\nDISABLED_SERVICES=openhands\n"\n', []),
    # compose takes bracketed names and any first character of a name
    ('a[0]="a\nDISABLED_SERVICES=openhands\n"\n', []),
    ('1N: "a\nDISABLED_SERVICES=openhands\n"\n', []),
    ('export -n="a\nDISABLED_SERVICES=openhands\n"\n', []),
    ('A="x" [b]="\nDISABLED_SERVICES=openhands\n"\n', []),
    ('DISABLED_SERVICES=openhands\n.n="\nDISABLED_SERVICES=\n"\n', ["openhands"]),
    ('A="x" B="\nDISABLED_SERVICES=openhands\n"\n', []),
    ('NOTE="never closed\nDISABLED_SERVICES=openhands\n', ["openhands"]),
    ('NOTE="one line" # "\nDISABLED_SERVICES=openhands\n', ["openhands"]),
    ('DISABLED_SERVICES="openhands\nlabel-studio"\n', ["openhands"]),
    # without a final newline
    ("DISABLED_SERVICES=openhands", ["openhands"]),
    ("DISABLED_SERVICES=openhands\nDISABLED_SERVICES=", []),
    ("DISABLED_SERVICES=openhands\r\nexport DISABLED_SERVICES =", []),
    ("DISABLED_SERVICES=openhands\nDISABLED_SERVICES=\r", []),
    ("DISABLED_SERVICES==openhands", ["=openhands"]),
    # read by the shell's rules, not compose's (read_env would list something else)
    ('DISABLED_SERVICES="a\\" openhands"\n', ["a\\"]),
    ('DISABLED_SERVICES="x\\nopenhands"\n', ["x\\nopenhands"]),
    ("DISABLED_SERVICES=openhands$$x\n", ["openhands$$x"]),
    # a non-breaking space before a name is whitespace, as to compose
    ("DISABLED_SERVICES=openhands\n\xa0DISABLED_SERVICES=\n", []),
    # NULs: bash drops them from what it reads and from a value, sed matches the raw line
    ("DISABLED_SERVICES=openhands\0\n", ["openhands"]),
    ("DISABLED_SERVICES=open\0hands\n", ["openhands"]),
    ('DISABLED_SERVICES=\0"openhands" langfuse\r\0\n', ["openhands"]),
    ("DISABLED_SERVICES=openhands\nDISABLED_\0SERVICES=\n", ["openhands"]),
    ('DISABLED_SERVICES=openhands\nNOTE=\0"a\nDISABLED_SERVICES=\n"\n', ["openhands"]),
    ('\0\ufeffNOTE="a\nDISABLED_SERVICES=openhands\n"\n', []),
    # a BOM with a NUL inside it is one to the scanner and not to sed (the three
    # escapes are its bytes)
    ('\udcef\udcbb\0\udcbfNOTE="a\nDISABLED_SERVICES=\n"\nDISABLED_SERVICES=openhands\n', ["openhands"]),
    ('DISABLED_SERVICES=openhands\n\udcef\udcbb\0\udcbf\n', ["openhands"]),
])
def test_parsed_as_the_host_scripts_parse_it(lm, tmp_path, text, expected):
    env_file = tmp_path / "opt.env"
    env_file.write_bytes(text.encode("utf-8", errors="surrogateescape"))

    [(value, names)] = _shell([env_file])

    assert names == expected
    _assert_readers_agree(env_file, value, names)


_PREFIXES = ["", "", "", "export ", "export\t", "  ", "\t", "# ", "#"]
_KEYS = ["DISABLED_SERVICES"] * 5 + ["NOTE", "a.b-c", "XDISABLED_SERVICES", "a[0]", "1N", "-n"]
_SEPARATORS = ["=", "=", "=", "=", " = ", "\t=", ": "]
_VALUES = ["", "openhands", "openhands,label-studio", " mcp-fetch  langfuse ", "openhands # n",
           "a#b", "# openhands", '"openhands langfuse"', "'mcp-fetch'", '"openhands" langfuse',
           '"openhands # n" # c', '"open', "'", '"', "=openhands"]
# the rest of a line: mostly nothing, else another assignment or the end of a block
_TAILS = [""] * 8 + [' B="x', " B='x", ' DISABLED_SERVICES=fetch', " # \"", '"', "'"]
_LINES = ["", '"', "'", 'end" # c', 'y" B="z', 'x" DISABLED_SERVICES="']
# only compared with the shell's own rules (_assert_readers_agree)
_ODD_LINES = ['DISABLED_SERVICES="a\\" openhands"', "DISABLED_SERVICES=a$$b", 'NOTE="a \\"',
              "NOTE=caf\udce9", "DISABLED_SERVICES=openhands\xa0langfuse"]


def _random_env_file(rng):
    lines = []
    for _ in range(rng.randint(0, 7)):
        kind = rng.random()
        if kind < .75:
            lines.append("".join(map(rng.choice, (_PREFIXES, _KEYS, _SEPARATORS, _VALUES, _TAILS))))
        else:
            lines.append(rng.choice(_ODD_LINES if kind > .97 else _LINES))
    text = "".join(line + rng.choice(["\n", "\n", "\r\n"]) for line in lines)
    if rng.random() < .4:
        text = text.rstrip("\r\n")
    if rng.random() < .2:
        text = "\ufeff" + text
    data = bytearray(text.encode("utf-8", errors="surrogateescape"))
    if rng.random() < .2:       # NULs anywhere: in names, quotes, the BOM
        for _ in range(rng.randint(1, 4)):
            data.insert(rng.randint(0, len(data)), 0)
    return bytes(data)


def test_random_env_files_are_read_as_the_host_scripts_read_them(tmp_path):
    rng = random.Random(385)
    paths = []
    for index in range(600):
        paths.append(tmp_path / f"{index}.env")
        paths[-1].write_bytes(_random_env_file(rng))

    results = _shell(paths)

    for path, (value, names) in zip(paths, results):
        _assert_readers_agree(path, value, names)
    assert sum(bool(names) for _, names in results) > 200      # the files do say something


def test_no_env_file_disables_nothing(lm, tmp_path):
    from api.optional_services import disabled_services
    assert disabled_services(tmp_path / "missing.env") == frozenset()
    assert disabled_services(tmp_path) == frozenset()       # a bind mount of a missing file


def test_an_env_file_that_cannot_be_read_raises(lm, tmp_path, monkeypatch):
    """The OSError that refuse_if_opted_out turns into 503 is not swallowed."""
    from api.optional_services import disabled_services

    def denied(*args, **kwargs):
        raise PermissionError(13, "Permission denied")
    (tmp_path / "opt.env").write_text("DISABLED_SERVICES=openhands\n")
    monkeypatch.setattr(Path, "read_bytes", denied)
    with pytest.raises(PermissionError):
        disabled_services(tmp_path / "opt.env")


# ── start ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", OPTIONAL)
def test_opted_out_service_is_not_started_but_can_be_stopped(lm, svc, secrets_set, name):
    secrets_set(f"DISABLED_SERVICES={name}")
    c = FakeContainer(name, "exited")
    svc.install(c)
    r = start(svc.api, name)
    assert r.status_code == 409, r.text
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert c.started == 0
    assert stop(svc.api, name).status_code == 200
    assert c.stopped == 1


@pytest.mark.parametrize("name", ["openhands", "label-studio", "mcp-fetch", "langfuse"])
def test_opted_out_service_is_not_created(lm, svc, secrets_set, monkeypatch, name):
    secrets_set('DISABLED_SERVICES="openhands, label-studio, mcp-fetch, langfuse"  # not here')

    async def fake_compose(*args, **kwargs):
        raise AssertionError("compose must not run")
    monkeypatch.setattr(svc.mod, "_compose", fake_compose)
    svc.install()
    assert start(svc.api, name).status_code == 409


def test_a_service_that_is_not_listed_still_starts(lm, svc, secrets_set):
    secrets_set("DISABLED_SERVICES=openhands")
    c = FakeContainer("label-studio", "exited")
    svc.install(c)
    assert start(svc.api, "label-studio").status_code == 200
    assert c.started == 1


@pytest.mark.parametrize("ui_name,compose_name", [("redis", "redis"), ("whisper-stt", "whisper"),
                                                  ("n8n", "n8n")])
def test_matched_on_the_compose_service_name(lm, svc, secrets_set, ui_name, compose_name):
    """Any listed service, not only the ones the scripts call optional."""
    secrets_set(f"DISABLED_SERVICES={compose_name}")
    svc.install()
    r = start(svc.api, ui_name)
    assert r.status_code == 409
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]


def test_unreadable_env_file_refuses_the_start(lm, svc, secrets_set, monkeypatch):
    from api import optional_services

    def unreadable(path):
        raise PermissionError(13, "Permission denied", str(path))
    monkeypatch.setattr(optional_services, "disabled_services", unreadable)
    c = FakeContainer("openhands", "exited")
    svc.install(c)
    r = start(svc.api, "openhands")
    assert r.status_code == 503 and "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert str(svc.mod._ENV_FILE) not in r.text
    assert c.started == 0


def test_list_says_why_a_service_cannot_be_started(lm, svc, secrets_set):
    secrets_set("DISABLED_SERVICES=openhands,redis")
    svc.install(FakeContainer("openhands", "exited"))
    body = svc.api.client.get("/api/services").json()

    assert {n for n, s in body.items() if s["disabled_reason"]} == {"openhands", "redis"}
    assert "DISABLED_SERVICES" in body["openhands"]["disabled_reason"]
    assert svc.api.client.get("/api/services/openhands").json()["disabled_reason"] \
        == body["openhands"]["disabled_reason"]


@pytest.mark.parametrize("listed,left_out", [
    ("mcp-fetch,mcp-browser", {"mcp-fetch", "mcp-browser", "mcp-relay", "mcp-egress"}),
    ("mcp-fetch", {"mcp-fetch"}),       # mcp-browser still needs them
    ("mcp-browser", {"mcp-browser"}),
])
def test_the_mcp_gateway_goes_with_the_last_server_behind_it(lm, svc, secrets_set, listed, left_out):
    secrets_set(f"DISABLED_SERVICES={listed}")
    svc.install(FakeContainer("mcp-relay", "exited"), FakeContainer("mcp-egress", "exited"))
    body = svc.api.client.get("/api/services").json()
    assert {n for n, s in body.items() if s["disabled_reason"]} == left_out
    reason = body["mcp-relay"]["disabled_reason"]
    assert reason is None or "only serves mcp-browser and mcp-fetch" in reason


# ── the other ways to start a container ──────────────────────────────────────

@pytest.mark.parametrize("state", ["running", "exited"])
def test_operations_restart_is_refused(dk, state):
    dk.env_file.parent.mkdir(parents=True, exist_ok=True)
    dk.env_file.write_text("DISABLED_SERVICES=openhands\n")
    dk.host.add("openhands", state)
    r = dk.client.post("/api/operations/restart-service", json={"service": "openhands"})
    assert r.status_code == 409, r.text
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert not [c for c in dk.exec.calls if "up" in c]


def test_rollback_does_not_start_a_stopped_opted_out_service(stack):
    _record(stack)
    stack.env_file.write_text("DISABLED_SERVICES=grafana\n")
    _labels(stack)
    _runs(stack)                                    # `ps --status running` says nothing
    r = _rollback(stack)
    assert r.status_code == 409, r.text
    assert "DISABLED_SERVICES" in r.json()["detail"]["message"]
    assert not stack.exec.find("tag")
    assert not [c for c in stack.exec.calls if "up" in c]


def test_rollback_of_a_running_opted_out_service_goes_on(stack):
    """A running one is still updated (#385), so it can be rolled back."""
    _record(stack)
    stack.env_file.write_text("DISABLED_SERVICES=grafana\n")
    _healthy_rollback(stack)
    assert _rollback(stack).status_code == 200


# ── monitoring (#24) ─────────────────────────────────────────────────────────
# An opted-out service has no container. Nothing that watches the host may then
# read it as down: Label Studio is off on Adapress for good.

def _prometheus(name):
    import yaml
    return yaml.safe_load((REPO / "configs" / "prometheus" / name).read_text(encoding="utf-8"))


def test_no_always_on_scrape_target_is_an_optional_service():
    """ServiceDown fires on up == 0 of every target not labelled profile_gated: one
    aimed at an optional service would fire for as long as the host opts out of it."""
    for job in _prometheus("prometheus.yml")["scrape_configs"]:
        for group in job.get("static_configs") or []:
            if (group.get("labels") or {}).get("profile_gated") == "true":
                continue
            for target in group.get("targets") or []:
                host = target.rsplit(":", 1)[0]
                assert host not in OPTIONAL, f"job {job['job_name']} scrapes {target}"


def test_no_alert_rule_names_an_optional_service():
    """Its absence must not be a condition of any alert; LoadoutServiceDegraded and
    ProfileServiceDown take their services from loadout-manager, which leaves the
    opted-out ones out (expected_services, left_out_now)."""
    for group in _prometheus("alerts.yml")["groups"]:
        for rule in group["rules"]:
            for name in OPTIONAL:
                assert not re.search(rf"\b{re.escape(name)}\b", rule["expr"]), (rule.get("alert"), name)
