"""
GET /api/network -> routes: what Caddy is configured to proxy (UI-1, #171).

Read from Caddy's admin API (`/config/apps/http/servers/`). The admin API
listens on 127.0.0.1 inside the caddy container, so it is read with
`docker exec caddy wget`, never as http://caddy:2019 (not reachable from
loadout-manager; docker/compose.caddy.yml).

CADDY_SERVERS is hand-written in the shape `caddy adapt` produces for
configs/caddy/Caddyfile.security (site block -> subroute -> one subroute per
`handle`, holding the forward_auth reverse_proxy, a rewrite and the proxy). It
was NOT captured from a running Caddy; the host check in the PR covers that.
"""

import json
import re
from pathlib import Path

import pytest

from test_no_fabricated_data import FakeDockerHost, dk  # noqa: F401  (dk is a fixture)

REPO = Path(__file__).resolve().parents[2]

FORWARD_AUTH = {"handler": "reverse_proxy",
                "handle_response": [{"match": {"status_code": [2]}, "routes": [
                    {"handle": [{"handler": "headers", "request": {"set": {"X-Authentik-Username": ["{http.reverse_proxy.header.X-Authentik-Username}"]}}}]}]}],
                "headers": {"request": {"set": {"X-Forwarded-Method": ["{http.request.method}"]}}},
                "rewrite": {"method": "GET", "uri": "/outpost.goauthentik.io/auth/caddy"},
                "upstreams": [{"dial": "authentik:9000"}]}


def _proxy(path, upstream, strip=None, auth=True):
    inner = []
    if auth:
        inner.append({"handle": [FORWARD_AUTH]})
    if strip:
        inner.append({"handle": [{"handler": "rewrite", "strip_path_prefix": strip}]})
    inner.append({"handle": [{"handler": "reverse_proxy", "upstreams": [{"dial": upstream}]}]})
    return {"group": "group2", "match": [{"path": [path]}],
            "handle": [{"handler": "subroute", "routes": inner}]}


CADDY_SERVERS = {"srv0": {"listen": [":443"], "routes": [
    {"match": [{"host": ["ai.local", "localhost"]}],
     "handle": [{"handler": "subroute", "routes": [
         {"group": "group1", "match": [{"path": ["/"]}],
          "handle": [{"handler": "subroute", "routes": [
              {"handle": [{"handler": "static_response", "headers": {"Location": ["https://ai.local/webui"]},
                           "status_code": 302}]}]}]},
         _proxy("/webui/*", "open-webui:8080", strip="/webui"),
         _proxy("/loadout/*", "loadout-manager:8800", strip="/loadout"),
         _proxy("/health", "loadout-manager:8800", auth=False),
     ]}],
     "terminal": True},
    {"handle": [{"handler": "subroute", "routes": [
        {"handle": [{"handler": "static_response", "status_code": 404}]}]}]},
]}}


def _fake_caddy(dk, servers=CADDY_SERVERS, rc=0, raw=None):
    dk.host.add("caddy", "running")
    dk.exec.on(lambda a: a[:3] == ["docker", "exec", "caddy"] and "wget" in a, rc=rc,
               lines=[raw if raw is not None else json.dumps(servers)])


def _net(dk):
    r = dk.client.get("/api/network")
    assert r.status_code == 200
    return r.json()


def test_routes_are_read_from_the_admin_api_inside_the_caddy_container(dk):
    _fake_caddy(dk)
    _net(dk)
    (cmd,) = dk.exec.find("wget")
    assert cmd[:4] == ["docker", "exec", "caddy", "wget"]
    assert cmd[-1] == "http://127.0.0.1:2019/config/apps/http/servers/"
    # not reached over the Docker network: caddy:2019 does not answer there
    assert not any("caddy:2019" in " ".join(c) for c in dk.exec.calls)


def test_routes_list_what_caddy_proxies(dk):
    _fake_caddy(dk)
    body = _net(dk)
    assert body["routes_available"] is True and body["routes_reason"] is None
    by_path = {r["path"]: r for r in body["routes"] if r["action"] == "proxy"}
    assert set(by_path) == {"/webui/*", "/loadout/*", "/health"}
    web = by_path["/webui/*"]
    assert web["hosts"] == ["ai.local", "localhost"]
    assert web["service"] == "open-webui" and web["upstreams"] == ["open-webui:8080"]
    assert web["auth"] == "authentik:9000"
    # the forward_auth check is a guard, not a route of its own
    assert not any(r["service"] == "authentik" for r in body["routes"])


def test_a_route_without_forward_auth_says_so(dk):
    _fake_caddy(dk)
    health = next(r for r in _net(dk)["routes"] if r["path"] == "/health")
    assert health["auth"] is None


def test_redirects_are_listed(dk):
    _fake_caddy(dk)
    redirects = [r for r in _net(dk)["routes"] if r["action"] == "redirect"]
    assert redirects == [{"hosts": ["ai.local", "localhost"], "path": "/", "action": "redirect",
                          "upstreams": [], "service": None,
                          "target": "https://ai.local/webui", "auth": None}]


def test_a_catch_all_with_no_proxy_adds_no_route(dk):
    _fake_caddy(dk)
    assert all(r["hosts"] for r in _net(dk)["routes"])      # the 404 site is not a route


def test_no_http_app_is_an_empty_list_not_an_error(dk):
    _fake_caddy(dk, raw="null")
    body = _net(dk)
    assert body["routes"] == [] and body["routes_available"] is True


def test_every_proxy_in_the_real_caddyfile_is_a_container_in_compose(dk):
    """The Caddyfile's upstreams are what the route list would show: each must be
    a container name that exists in the compose files (fixture sanity check)."""
    text = (REPO / "configs" / "caddy" / "Caddyfile.security").read_text()
    upstreams = set(re.findall(r"^\s*reverse_proxy\s+([\w.-]+):\d+", text, re.M))
    containers = {s["container"] for s in dk.runtime.compose_catalog()} | \
                 {s["name"] for s in dk.runtime.compose_catalog()}
    # loadout-manager-caddy is a network alias of loadout-manager that exists on ai-loadout
    # only (docker/compose.loadout.yml); see test_trusted_proxy_default.py
    aliases = {"loadout-manager-caddy"}
    assert upstreams and upstreams <= containers | aliases | {"authentik"}, upstreams - containers
    assert "loadout-manager" in containers


def test_caddy_not_running_means_no_routes_and_no_exec(dk):
    dk.host.add("caddy", "exited")
    body = _net(dk)
    assert body["routes"] == [] and body["routes_available"] is False
    assert "not running" in body["routes_reason"]
    assert not dk.exec.find("wget")


def test_caddy_not_deployed_means_no_routes(dk):
    body = _net(dk)
    assert body["routes_available"] is False and "not running" in body["routes_reason"]
    assert not dk.exec.find("wget")


def test_docker_down_means_routes_unknown(dk):
    dk.host.error = dk.host.DockerException("socket gone")
    body = _net(dk)
    assert body["routes_available"] is False
    assert body["routes_reason"] == f"cannot tell whether caddy is running: {body['caddy_reason']}"
    assert "socket gone" not in body["routes_reason"]


def test_admin_api_failure_is_reported_with_its_exit_code(dk):
    _fake_caddy(dk, rc=1, raw="wget: can't connect to remote host (127.0.0.1): Connection refused")
    body = _net(dk)
    assert body["routes"] == [] and body["routes_available"] is False
    assert body["routes_reason"] == ("could not read Caddy's admin API in the caddy container "
                                     "(exit 1); see the loadout-manager log")


@pytest.mark.parametrize("raw", ["<html>nope</html>", "[1, 2]", '{"srv0": "x"}'])
def test_garbage_from_the_admin_api_is_unavailable(dk, raw):
    _fake_caddy(dk, raw=raw)
    body = _net(dk)
    assert body["routes"] == [] and body["routes_available"] is False
    assert body["routes_reason"] == ("Caddy's config has an unexpected shape; "
                                     "see the loadout-manager log")



def test_a_forward_auth_check_that_is_not_authentiks_still_guards_its_routes(dk):
    other = {**FORWARD_AUTH, "rewrite": {"method": "GET", "uri": "/api/verify"},
             "upstreams": [{"dial": "authelia:9091"}]}
    _fake_caddy(dk, {"srv0": {"routes": [{"handle": [other]}, {"handle": [
        {"handler": "reverse_proxy", "upstreams": [{"dial": "n8n:5678"}]}]}]}})
    (route,) = _net(dk)["routes"]
    assert route["upstreams"] == ["n8n:5678"] and route["auth"] == "authelia:9091"


def test_what_the_walk_does_not_know_is_skipped_not_an_error(dk):
    """An upstream without an address (Caddy's dynamic upstreams), and entries
    that are not objects."""
    _fake_caddy(dk, {"srv0": {"routes": [{"match": [{"path": ["/x"]}], "handle": [
        "not a handler",
        {"handler": "reverse_proxy",
         "upstreams": [{"max_requests": 3}, "not an upstream", {"dial": "n8n:5678"}]}]}]}})
    body = _net(dk)
    assert body["routes_available"] is True
    assert [(r["path"], r["upstreams"]) for r in body["routes"]] == [("/x", ["n8n:5678"])]
