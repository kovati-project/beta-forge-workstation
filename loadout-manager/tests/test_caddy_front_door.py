"""
What the Caddy front door does before any app is involved, against a REAL Caddy
(tests/caddy_harness.py, stand-in upstreams): the redirect from an app's address without
the slash keeps the query and cannot be led to another host by it, and every listener offers HTTP/1.1 (and
HTTP/2 over TLS) but not HTTP/3, which compose does not publish
(docs/runbooks/caddy-subpaths.md). Skipped without a caddy binary (CADDY_BIN, or `caddy`
on PATH); the HTTPS tests also need a `curl` that speaks HTTP/2.
"""

import re
import shutil
import socket
import subprocess
import time

import pytest

from caddy_harness import CADDYFILE, CaddySite, Upstream, WholeFile, adapted, caddy_binary, containers

needs_caddy = pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (set CADDY_BIN)")

TEXT = CADDYFILE.read_text(encoding="utf-8")
# apps served under a path of ai.local
PREFIXES = ["/grafana", "/n8n", "/jupyter", "/loadout", "/label-studio", "/prometheus", "/minio", "/v1"]
# apps that moved to their own hostname
MOVED = ["/webui", "/dify", "/openhands", "/langfuse"]
# path -> (status, where its redirect goes, before the query)
REDIRECTS = {**{p: (301, f"{p}/") for p in PREFIXES},
             **{p: (302, f"https://{p[1:]}.ai.local/") for p in MOVED}}
HTTPS_NAMES = sorted({a.strip() for s in re.findall(WholeFile.SITE, TEXT, re.M)
                      if s not in (":80", "http://:2021", "https://") for a in s.split(",")})


def test_every_bare_prefix_redirect_is_tested():
    assert sorted(re.findall(r"^\tredir (/[\w-]+) \1/\S* permanent$", TEXT, re.M)) == sorted(PREFIXES)
    assert sorted(re.findall(r"^\tredir (/[\w-]+) https://\S+$", TEXT, re.M)) == sorted(MOVED)


# ── the redirect from /app to /app/, or to the app's hostname ───────────────

# (query as sent, query of the redirect)
QUERIES = [(q, q) for q in (
    "?a=1", "?orgId=1&from=now-1h", "?a=1&a=2&b=%20x+y;c", "??a",
    # nothing in a query can change where the redirect goes
    "?next=//elsewhere.example/&u=https://elsewhere.example/", "?\\\\elsewhere.example",
    "?@elsewhere.example/", "?.elsewhere.example", "?:443@elsewhere.example",
    "?x=%2F%2Felsewhere.example&y=%0d%0aLocation:%20https://elsewhere.example",
    # sent back as it came: Caddy's own placeholders in it are not filled in
    "?x={env.HOME}&y={http.request.host}&z={?query}",
)] + [("", ""), ("?", "")]     # no query: no stray "?"


@pytest.fixture(scope="module")
def site():
    ups = {name: Upstream(name) for name in containers()}
    with CaddySite(["ai.local, localhost"], ups) as caddy:
        yield caddy
    for up in ups.values():
        up.stop()


@needs_caddy
@pytest.mark.parametrize("prefix", REDIRECTS)
@pytest.mark.parametrize("sent,kept", QUERIES)
def test_the_redirect_keeps_the_query_and_its_target(site, prefix, sent, kept):
    expected, target = REDIRECTS[prefix]
    status, _, headers = site.request("ai.local", prefix + sent)
    assert (status, headers.get_all("Location")) == (expected, [target + kept])


# `{}` is the app's name, `{upper}` the same in capitals, `{escaped}` with its first letter escaped
SPELLINGS = ["//{}", "///{}", "/{upper}", "/{escaped}", "/x/../{}", "/./{}", "//elsewhere.example/{}",
             "/\\elsewhere.example/../{}", "http://elsewhere.example/{}"]


@needs_caddy
@pytest.mark.parametrize("prefix", ["/grafana", *MOVED])
@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_no_spelling_of_the_path_redirects_somewhere_else(site, prefix, spelling, method):
    name = prefix[1:]
    path = spelling.format(name, upper=name.upper(), escaped=f"%{ord(name[0]):02x}{name[1:]}")
    status, _, headers = site.request("ai.local", path + "?x=1", method=method)
    location = headers.get("Location")
    assert location in (None, REDIRECTS[prefix][1] + "?x=1"), (status, location)


# ── HTTP versions ───────────────────────────────────────────────────────────

@needs_caddy
def test_every_listener_offers_http_1_and_2_only():
    """Caddy's own reading of the real file."""
    servers = adapted()["apps"]["http"]["servers"].values()
    assert sorted(a for s in servers for a in s["listen"]) == [":2021", ":443", ":80"]
    assert [s.get("protocols") for s in servers] == [["h1", "h2"]] * len(servers)


def _curl(caddy, url, version="--http1.1"):
    """(exit status, HTTP version used, status code, response headers in lower case)."""
    host, port = re.match(r"https?://([^/:]+):(\d+)", url).groups()
    # the catch-all's certificate is for another name
    trust = ["--insecure"] if host == "unknown.invalid" else ["--cacert", str(caddy.root_certificate)]
    run = subprocess.run(["curl", "-q", "-sS", "--noproxy", "*", "--max-time", "10", version, *trust,
                          "--resolve", f"{host}:{port}:127.0.0.1", "-D", "-", "-o", "/dev/null",
                          "-w", "%{http_version} %{http_code}", url], capture_output=True, text=True, timeout=20)
    headers, _, last = run.stdout.lower().rpartition("\n")
    used, code = last.split()
    return run.returncode, used, int(code), headers


@pytest.fixture(scope="module")
def front():
    """The whole file, HTTPS sites as HTTPS."""
    curl = shutil.which("curl")
    if not curl or "HTTP2" not in subprocess.run([curl, "-V"], capture_output=True, text=True).stdout:
        pytest.skip("no curl with HTTP/2")
    ups = {name: Upstream(name) for name in containers()}
    with WholeFile(ups, tls=True) as caddy:
        # the certificates are issued just after start
        end = time.monotonic() + 30
        for name in HTTPS_NAMES:
            while not caddy.root_certificate.exists() or _curl(caddy, f"https://{name}:{caddy.port}/")[0]:
                assert time.monotonic() < end, f"no certificate for {name}"
                time.sleep(0.1)
        yield caddy
    for up in ups.values():
        up.stop()


@needs_caddy
@pytest.mark.parametrize("name", [*HTTPS_NAMES, "unknown.invalid"])
@pytest.mark.parametrize("asked,used", [("--http1.1", "1.1"), ("--http2", "2")])
def test_https_answers_without_announcing_http_3(front, name, asked, used):
    failed, got, status, headers = _curl(front, f"https://{name}:{front.port}/", asked)
    assert (failed, got) == (0, used) and 200 <= status < 500, (failed, got, status)
    assert "alt-svc" not in headers, headers


@needs_caddy
def test_the_tests_caddy_listens_on_loopback_only(front):
    """A listener on every interface would hold 127.0.0.2 as well."""
    for port in (front.port, front.http_port, front.metrics_port):
        with socket.socket() as s:
            s.bind(("127.0.0.2", port))


@needs_caddy
def test_nothing_listens_for_http_3(front):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", front.port))        # "address already in use" if Caddy has a QUIC listener


@needs_caddy
def test_the_plain_http_listeners_answer_http_1_1(front):
    for url, expected in ((f"http://ai.local:{front.http_port}/a?b=1", 301),
                          (f"http://127.0.0.1:{front.metrics_port}/metrics", 200)):
        failed, used, status, headers = _curl(front, url)
        assert (failed, used, status) == (0, "1.1", expected), url
        assert "alt-svc" not in headers, headers
