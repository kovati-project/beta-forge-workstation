"""
The Caddy test harness itself (tests/caddy_harness.py): a port that someone else holds,
a Caddy that does not start, what is left behind, and where it listens. Skipped without
a caddy binary (CADDY_BIN, or `caddy` on PATH).
"""

import secrets
import socket
from contextlib import contextmanager

import pytest

import caddy_harness
from caddy_harness import CaddySite, Upstream, WholeFile, caddy_binary, containers

pytestmark = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

HOST = "langfuse.ai.local"
SIGNED_IN = {"Cookie": "session=ok"}


@pytest.fixture
def app():
    up = Upstream("langfuse")
    yield up
    up.stop()


@contextmanager
def held(port, shared):
    """Someone else listens on `port`; with `shared`, the way another Caddy does (SO_REUSEPORT)."""
    with socket.socket() as s:
        if shared:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.bind(("127.0.0.1", port))
        s.listen()
        yield


def claimed(port):
    """Whether a harness run holds `port` (the name is what other runs look for)."""
    with socket.socket(socket.AF_UNIX) as s:
        try:
            s.bind(f"\0caddy-harness-port-{port}")
        except OSError:
            return True
    return False


def offer_first(monkeypatch, *ports):
    """The next random picks are `ports`, then chance again."""
    real, first = secrets.randbelow, iter(ports)
    monkeypatch.setattr(secrets, "randbelow", lambda n: next((p - 20000 for p in first), None) or real(n))


def gone(caddy, authentik_port):
    """Nothing is left of `caddy`: no folder, no process, no stand-in, no claimed port."""
    assert not any(claimed(port) for port in caddy._ports())
    assert not caddy.dir.exists()
    assert caddy.proc is None or caddy.proc.poll() is not None
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", authentik_port), timeout=5)


@pytest.mark.parametrize("shared", [False, True], ids=["refused", "shared"])
def test_a_held_port_is_replaced(app, shared):
    caddy = CaddySite([HOST], {"langfuse": app})
    taken = caddy.port
    with held(taken, shared), caddy:
        assert caddy.port != taken
        assert claimed(caddy.port) and not claimed(taken)
        for _ in range(10):         # a shared port would give some of these to the other listener
            assert caddy.request(HOST, "/x", SIGNED_IN)[:2] == (200, {"upstream": "langfuse", "path": "/x"})


def test_every_port_of_the_whole_file_is_chosen_anew(app, monkeypatch):
    caddy = WholeFile(dict.fromkeys(containers(), app), admin=True)
    before = (caddy.port, caddy.http_port, caddy.metrics_port, caddy.admin_port)
    offer_first(monkeypatch, *before)       # chance could offer an old one again
    with held(caddy.admin_port, shared=False), caddy:
        after = (caddy.port, caddy.http_port, caddy.metrics_port, caddy.admin_port)
        assert all(a != b for a, b in zip(after, before))
        caddy.reload()              # on the new admin port


@pytest.mark.parametrize("name", ["http_port", "metrics_port", "admin_port"])
def test_a_shared_port_of_the_whole_file_is_noticed(app, name):
    caddy = WholeFile(dict.fromkeys(containers(), app), admin=True)
    taken = getattr(caddy, name)
    with held(taken, shared=True), caddy:
        assert getattr(caddy, name) != taken


def test_a_port_another_run_has_claimed_is_not_chosen(app, monkeypatch):
    first = CaddySite([HOST], {"langfuse": app})       # not listening yet: only the claim tells
    offer_first(monkeypatch, first.port)
    assert CaddySite([HOST], {"langfuse": app}).port != first.port
    port = caddy_harness.free_port()
    caddy_harness._release([port])                      # as if it were another process's
    with socket.socket(socket.AF_UNIX) as other:
        other.bind(f"\0caddy-harness-port-{port}")
        offer_first(monkeypatch, port)
        assert caddy_harness.free_port() != port


def test_it_cannot_be_entered_twice(app):
    caddy = CaddySite([HOST], {"langfuse": app})
    with caddy:
        with pytest.raises(RuntimeError, match="only once"):
            caddy.__enter__()
        assert caddy.request(HOST, "/x", SIGNED_IN)[0] == 200      # the running one is unharmed
    assert not claimed(caddy.port)
    with pytest.raises(RuntimeError, match="only once"):
        caddy.__enter__()


def test_a_config_caddy_cannot_load_is_raised_at_once_and_leaves_nothing(app):
    caddy = WholeFile(dict.fromkeys(containers(), app), edits=[("grace_period 5s", "grace_period nonsense")])
    port, authentik_port = caddy.port, caddy.authentik.port
    with pytest.raises(RuntimeError, match="(?s)caddy exited: .*nonsense"):
        caddy.__enter__()
    assert caddy.port == port       # not tried again
    gone(caddy, authentik_port)


@pytest.mark.parametrize("script,message,starts", [
    ("exec sleep 60", "caddy did not start", 1),
    ("echo 'bind: address already in use' >&2; exit 1", "address already in use", CaddySite.TRIES),
], ids=["never serves", "every port taken"])
def test_a_caddy_that_does_not_come_up_leaves_nothing(app, tmp_path, monkeypatch, script, message, starts):
    fake = tmp_path / "caddy"
    fake.write_text(f"#!/bin/sh\necho start >> '{tmp_path}/starts'\n{script}\n")
    fake.chmod(0o700)
    monkeypatch.setenv("CADDY_BIN", str(fake))
    monkeypatch.setattr(CaddySite, "START_SECONDS", 1)
    caddy = CaddySite([HOST], {"langfuse": app})
    authentik_port = caddy.authentik.port
    with pytest.raises(RuntimeError, match=message):
        caddy.__enter__()
    assert (tmp_path / "starts").read_text().split() == ["start"] * starts
    gone(caddy, authentik_port)


def test_an_object_that_is_never_entered_leaves_nothing(app):
    caddy = CaddySite([HOST], {"langfuse": app})
    assert not caddy.dir.exists() and "authentik" not in vars(caddy)


def test_it_listens_on_loopback_only(app):
    """A listener on every interface would hold 127.0.0.2 as well."""
    with CaddySite([HOST], {"langfuse": app}) as caddy:
        with socket.socket() as s:
            s.bind(("127.0.0.2", caddy.port))


def test_a_stand_in_binds_its_own_port(monkeypatch):
    """No port is chosen first and bound later, so nothing can take it in between."""
    monkeypatch.setattr(caddy_harness, "free_port", lambda: pytest.fail("chosen before it is bound"))
    up = Upstream("x")
    try:
        assert up.port == up.server.server_address[1] != 0
    finally:
        up.stop()
