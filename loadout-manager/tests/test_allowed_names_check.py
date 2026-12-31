"""
PATCH /api/config checks that this page stays reachable before saving
LOADOUT_ALLOWED_HOSTS or LOADOUT_ALLOWED_ORIGINS: the Host and Origin of the
request that saves must still be accepted with the new value.
"""

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from test_sign_in_lockout import ADMIN_HEADERS, CADDY_IP, lock  # noqa: F401 (lock is a fixture)

HOSTS, ORIGINS = "LOADOUT_ALLOWED_HOSTS", "LOADOUT_ALLOWED_ORIGINS"
NAME = "box.example.test"
ORIGIN = f"https://{NAME}"
LISTED = {ORIGINS: f"{ORIGINS}={ORIGIN}\n", HOSTS: f"{HOSTS}={NAME}\n"}


@pytest.fixture
def names(lock, monkeypatch):
    for var in (HOSTS, ORIGINS, "WORKSTATION_HOST"):
        monkeypatch.delenv(var, raising=False)
    return lock


class Page:
    """A browser (with ``origin``) or a script (without) that reaches the API at ``url``."""

    def __init__(self, names, url=ORIGIN, origin=ORIGIN, sign_in="false"):
        self.client = TestClient(names.client.app, base_url=url, client=(CADDY_IP, 50000),
                                 raise_server_exceptions=False)
        self.headers = dict(ADMIN_HEADERS)
        if origin:
            self.headers.update({"Origin": origin, "X-Requested-With": "test"})
        self.env = names.env_file
        self.sign_in = sign_in

    def saved(self, *lines):
        self.env.write_text(f"LOADOUT_REQUIRE_AUTH={self.sign_in}\n" + "".join(lines))
        return self

    def save(self, key, value):
        return self.client.patch(f"/api/config/{key}", json={"value": value}, headers=self.headers)

    def read(self):
        return self.client.get("/api/config", headers=self.headers).status_code


def _refused(page, key, value):
    before = page.env.read_bytes()
    r = page.save(key, value)
    assert r.status_code == 409, r.text
    assert page.env.read_bytes() == before
    assert page.read() == 200
    message = r.json()["detail"]["message"]
    assert message.startswith("The check that this page stays reachable did not pass")
    return message


def _accepted(page, key, value):
    r = page.save(key, value)
    assert r.status_code == 200, r.text
    assert f"{key}={value}" in page.env.read_text()
    assert page.read() == 200


@pytest.mark.parametrize("sign_in", ["true", "false"])
@pytest.mark.parametrize("key,value", [
    (ORIGINS, ""), (ORIGINS, "https://other.example.test"), (ORIGINS, f"http://{NAME}"),
    (ORIGINS, f"{ORIGIN}:8443"), (ORIGINS, "http://[x"), (ORIGINS, "*"),
    (HOSTS, ""), (HOSTS, "other.example.test"), (HOSTS, "*.other.test"), (HOSTS, f"*.{NAME}"),
])
def test_refused(names, sign_in, key, value):
    origin = ORIGIN if key == ORIGINS else None
    page = Page(names, origin=origin, sign_in=sign_in).saved(LISTED[key])
    message = _refused(page, key, value)
    assert f"'{origin or NAME}'" in message and "https://ai.local/loadout/" in message


@pytest.mark.parametrize("key,value", [
    (ORIGINS, f"https://other.example.test,{ORIGIN}"),
    (ORIGINS, f"{ORIGIN.upper()}/"),
    (ORIGINS, f"  {ORIGIN}  "),
    (HOSTS, f"other.example.test, {NAME.upper()}"),
    (HOSTS, f"{NAME}:8800"),
    (HOSTS, "*.example.test"),
    (HOSTS, ".example.test"),
])
def test_a_value_that_still_accepts_the_page_is_saved(names, key, value):
    page = Page(names, origin=ORIGIN if key == ORIGINS else None).saved(LISTED[key])
    r = page.save(key, value)
    assert r.status_code == 200, r.text
    assert page.read() == 200


@pytest.mark.parametrize("key", [HOSTS, ORIGINS])
@pytest.mark.parametrize("url,origin", [
    ("http://localhost:8800", None),
    ("http://localhost:8800", "http://localhost:8800"),
    ("https://ai.local", "https://ai.local"),
    ("http://127.0.0.1:8800", "http://127.0.0.1:8800"),
    ("http://10.1.2.3:8800", "http://10.1.2.3:8800"),
    ("http://10.1.2.3:8800", None),
    ("http://loadout-manager:8800", None),
], ids=["localhost-script", "localhost", "ai.local", "loopback", "ip", "ip-script", "service-name"])
def test_an_address_that_needs_no_entry_is_never_refused(names, key, url, origin):
    page = Page(names, url, origin).saved(LISTED[HOSTS], LISTED[ORIGINS])
    _accepted(page, key, "")
    _accepted(page, key, "other.example.test" if key == HOSTS else "https://other.example.test")


def test_a_script_without_an_origin_is_only_held_to_its_host(names):
    page = Page(names, origin=None).saved(LISTED[HOSTS], LISTED[ORIGINS])
    _accepted(page, ORIGINS, "")


@pytest.mark.parametrize("key,other", [(ORIGINS, HOSTS), (HOSTS, ORIGINS)])
def test_a_name_the_other_setting_has_too(names, key, other):
    page = Page(names, origin=None).saved(LISTED[HOSTS], LISTED[ORIGINS])
    _accepted(page, key, "")
    _refused(page, other, "")


def test_the_origin_is_checked_beside_another_host(names):
    """A development front end that passes its own origin on."""
    front = "http://localhost:5173"
    page = Page(names, "http://localhost:8800", front).saved(f"{ORIGINS}={front}\n")
    assert f"'{front}'" in _refused(page, ORIGINS, "")


def test_the_workstation_name_needs_no_entry(names):
    page = Page(names).saved(f"WORKSTATION_HOST={NAME}\n", LISTED[HOSTS], LISTED[ORIGINS])
    _accepted(page, ORIGINS, "")
    _accepted(page, HOSTS, "")


@pytest.mark.parametrize("key", [HOSTS, ORIGINS])
def test_a_setting_the_environment_overrides_is_saved(names, monkeypatch, key):
    monkeypatch.setenv(key, NAME if key == HOSTS else ORIGIN)
    page = Page(names, origin=ORIGIN if key == ORIGINS else None).saved()
    _accepted(page, key, "")


@pytest.mark.parametrize("key,value", [(ORIGINS, f"'{ORIGIN}'"), (HOSTS, f'"{NAME}"')])
def test_the_value_is_checked_as_it_will_be_read(names, key, value):
    page = Page(names, origin=ORIGIN if key == ORIGINS else None).saved(LISTED[key])
    r = page.save(key, value)
    assert r.status_code == 200, r.text
    assert page.read() == 200


def test_an_entry_that_is_no_address_is_passed_over(names):
    page = Page(names).saved(LISTED[HOSTS], f"{ORIGINS}=http://[x,{ORIGIN}\n")
    assert page.read() == 200
    _accepted(page, ORIGINS, f"http://a[b],{ORIGIN}")


def test_a_page_whose_own_entry_is_no_address(names):
    odd = "http://[x"
    page = Page(names, "http://localhost:8800", odd).saved(f"{ORIGINS}={odd}\n")
    assert f"'{odd}'" in _refused(page, ORIGINS, "")


WS = "ws.example.test"


@pytest.mark.parametrize("host,origin,key,value,passes", [
    ("10.1.2.3:8800", None, HOSTS, "", True),
    ("[::1]:8800", "http://[::1]:8800", ORIGINS, "", True),
    ("loadout-manager:8800", None, HOSTS, "", True),
    ("box.local", None, HOSTS, "", True),
    ("ai.local", "https://ai.local", ORIGINS, "", True),
    ("", None, HOSTS, "", True),
    (WS, f"https://{WS}", ORIGINS, "", True),
    (NAME, None, HOSTS, NAME, True),
    (f"{NAME}:8800", None, HOSTS, "*.example.test", True),
    (NAME, None, ORIGINS, ORIGIN, True),
    (NAME, ORIGIN, ORIGINS, ORIGIN, True),
    (NAME, "http://[x", ORIGINS, f"http://[x,{ORIGIN}", True),
    (NAME, None, HOSTS, "", False),
    (NAME, None, HOSTS, "other.example.test", False),
    (NAME, ORIGIN, ORIGINS, "", False),
    (NAME, ORIGIN, ORIGINS, f"http://{NAME}", False),
    ("other.example.test", ORIGIN, ORIGINS, ORIGIN, False),
    ("10.1.2.3:8800", "http://10.9.9.9:8800", ORIGINS, "", False),
    (NAME, "http://[x", ORIGINS, ORIGIN, False),
    ("http://[x", None, HOSTS, "", False),
    (":8800", None, HOSTS, "", False),
])
def test_the_check_agrees_with_the_real_ones(names, host, origin, key, value, passes):
    """refused_address is None exactly when check_host and check_csrf both pass
    with the value written."""
    headers = {"host": host, "x-requested-with": "test"}
    if origin:
        headers["origin"] = origin
    request = Request({"type": "http", "method": "PATCH", "scheme": "https", "query_string": b"",
                       "server": ("testserver", 443), "client": (CADDY_IP, 50000),
                       "path": f"/api/config/{key}",
                       "headers": [(k.encode(), v.encode()) for k, v in headers.items()]})
    before = f"LOADOUT_REQUIRE_AUTH=false\nWORKSTATION_HOST={WS}\n"
    names.env_file.write_text(before)
    refused = names.access.refused_address(request, (key, value))
    names.env_file.write_text(f"{before}{key}={value}\n")
    real = names.access.check_host(request) is None and names.access.check_csrf(request) is None
    assert (refused is None, real) == (passes, passes)


@pytest.mark.parametrize("key,value", [("WANDB_API_KEY", "other"), ("LOADOUT_ADMIN_GROUP", "")])
def test_other_settings_are_not_checked(names, key, value):
    page = Page(names).saved(LISTED[HOSTS], LISTED[ORIGINS])
    _accepted(page, key, value)
