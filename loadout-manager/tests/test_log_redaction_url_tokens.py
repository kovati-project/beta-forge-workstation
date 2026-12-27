"""
Credentials written into a URL without a `user:password` pair, or as a signature
in its query, are blanked like URL passwords (#480 follow-up).
"""


import pytest
from linear_time import SHRINK, assert_linear, built

TOKEN = "tok-Xr55-unlisted"


@pytest.fixture
def secrets_api(main_module, tmp_path, monkeypatch):
    """api.secrets with no docker/.env. Imported here, not at the top: it binds
    its paths at import, which must happen after the harness has set them."""
    from api import secrets as module
    monkeypatch.setattr(module, "ENV_FILE", tmp_path / ".env")
    return module


@pytest.mark.parametrize("text,shown", [
    (f"GET http://{TOKEN}@host/v1", "GET http://***@host/v1"),
    (f"GET http://{TOKEN}@host:8080/v1/models ok", "GET http://***@host:8080/v1/models ok"),
    (f"clone https://{TOKEN}:@git.example.com/a.git", "clone https://***@git.example.com/a.git"),
    (f"url='https://{TOKEN}@[fd00::5]:80'", "url='https://***@[fd00::5]:80'"),
    (f"http://{TOKEN}@host?x=1", "http://***@host?x=1"),
    (f"http://a@{TOKEN}@host/", "http://***@host/"),
    (f"http://user:@{TOKEN}/x@host/", "http://user:***@host/"),
    (f"ssh://git@host/r then http://{TOKEN}@host/", "ssh://git@host/r then http://***@host/"),
    (f"ssh://git@host/r,http://{TOKEN}@host/", "ssh://git@host/r,http://***@host/"),
    (f"http://h/f?sig={TOKEN}", "http://h/f?sig=***"),
    (f"http://h/f?a=1&sig={TOKEN}&b=2", "http://h/f?a=1&sig=***&b=2"),
    (f"http://h/f?Signature={TOKEN}#top", "http://h/f?Signature=***#top"),
    (f"http://h/f?X-Amz-Signature={TOKEN}", "http://h/f?X-Amz-Signature=***"),
    (f'"GET /f?sig={TOKEN} HTTP/1.1" 200', '"GET /f?sig=*** HTTP/1.1" 200'),
    # already covered by the NAME=value rule; kept that way
    (f"http://h/f?token={TOKEN}", "http://h/f?token=***"),
    (f"http://h/f?access_token={TOKEN}", "http://h/f?access_token=***"),
    # a user name with an unencoded "@": nothing of the userinfo is kept
    (f"http://bob@corp.com:{TOKEN}@h/v1", "http://***@h/v1"),
    (f"http://bob@corp.com:{TOKEN}@[fd00::5]:80/v1", "http://***@[fd00::5]:80/v1"),
    (f"http://bob@corp.com:pa/{TOKEN}@h/v1", "http://***@h/v1"),
    (f"http://bob@corp.com:/{TOKEN}@h", "http://***@h"),
    (f"http://bob@corp.com:pa?{TOKEN}@h", "http://***@h"),
    (f"http://bob@corp.com:pa@{TOKEN}@h", "http://***@h"),
    (f"http://a@b@corp.com:{TOKEN}@h:8080/x", "http://***@h:8080/x"),
    (f"ssh://bob@corp.com:{TOKEN}@host/r", "ssh://***@host/r"),
    (f"http://bob@corp.com:{TOKEN}@h then http://x:{TOKEN}@h",
     "http://***@h then http://x:***@h"),
    (f"http://{TOKEN}@[fd00::5]:80/x@y", "http://***@[fd00::5]:80/x@y"),
    (f"http://{TOKEN}@host:8080/a@b", "http://***@host:8080/a@b"),
    (f"http://{TOKEN}@host:8080),x@y", "http://***@y"),
])
def test_url_tokens_and_signatures_are_blanked(secrets_api, text, shown):
    assert secrets_api.redact(text) == shown
    assert secrets_api.redact_log(text + "\n") == shown + "\n"


@pytest.mark.parametrize("text", [
    "password reset sent to bob@example.com",
    "mailto:bob@example.com",
    "see http://example.com and write to bob@example.com",
    "http://example.com/users/bob@example.com",
    "http://example.com:8080/a@b",
    "http://example.com?mail=bob@example.com",
    "http://example.com#bob@example.com",
    "<a href=http://example.com>bob@example.com</a>",
    r"http://example.com\nbob@example.com",
    "http://[::1]:8080/x@y",
    "http://h/f?design=1&sigma=2&assign=3",
    "ssh://git@github.com:22/x/y",
    "git+SSH://deploy@host/repo.git",
    "ssh://git@host",
    "ssh://git@host:22/x@y",
    "ssh://git@[fd00::5]:22/x@y",
    "git+ssh://git@github.com/org/repo.git@v1.0",
    "http://example.com?to=bob@example.com:x@y",
    "http://example.com#bob@example.com:x@y",
])
def test_ordinary_text_is_unchanged(secrets_api, text):
    assert secrets_api.redact(text) == text


@pytest.mark.parametrize("parts", [
    ("http://", ("a", 80_000)), (("://", 30_000),), ("http://", ("a@", 40_000)),
    (("?", 80_000),), (("?x-amz-", 10_000),), ("http://", ("a:", 40_000), "@"),
    # 200k characters around an "@" in the user name
    ("http://", ("a@", 100_000)), ("http://", ("a@", 50_000), ":", ("b@", 50_000)),
    (("http://a@b:", 20_000),), ("http://", ("a@b:/", 40_000)),
    ("http://a@[", (":", 200_000)), ("http://a@b:", ("1", 200_000), "@"),
    ("http://a@", ("b", 200_000), ":c/d@"),
])
def test_time_is_linear_in_the_text(secrets_api, parts):
    assert_linear(secrets_api.redact, built(parts), built(parts, SHRINK))
