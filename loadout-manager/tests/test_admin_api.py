"""
api/admin.py user + group endpoints against a faked Authentik (#54, #60).

Authentik's HTTP API is replaced by an in-memory fake served through
``httpx.MockTransport``; nothing leaves the process. The fake follows the API
schema of the Authentik release pinned in docker/compose.auth.yml
(``AUTHENTIK_VERSION`` below; schema.yml at tag version/<it> of
goauthentik/authentik): the response objects carry the fields of ``User``,
``UserGroup``, ``Group`` and ``Pagination``, and every request body is checked
against ``UserRequest``, ``PatchedUserRequest``, ``UserPasswordSetRequest`` and
``UserAccountRequest``. A request outside the schema is recorded in
``fake.violations`` and fails the test. This proves the requests match the
schema, not that a live Authentik accepts them; that is still checked on the host.
"""

import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]

# The release whose API schema the fake follows. When the pin in compose moves,
# test_fake_follows_the_pinned_authentik fails: re-check the fields below
# against that release's schema.yml, then update this.
AUTHENTIK_VERSION = "2025.2.4"

ADMIN_PK = "11111111-1111-1111-1111-111111111111"
DEV_PK = "22222222-2222-2222-2222-222222222222"
USER_PK = "33333333-3333-3333-3333-333333333333"

# Writable fields of UserRequest / PatchedUserRequest (2025.2.4); UserRequest
# requires username and name.
USER_REQUEST_FIELDS = {"username", "name", "is_active", "last_login", "groups", "email",
                       "attributes", "path", "type"}
USER_REQUEST_REQUIRED = {"username", "name"}


class FakeAuthentik:
    """/api/v3/core/{users,groups}/ of Authentik 2025.2.4, as admin.py uses them."""

    def __init__(self):
        self.groups = {}
        for num, (pk, name) in enumerate([(ADMIN_PK, "Administrator"), (DEV_PK, "Developer"),
                                          (USER_PK, "User")], start=1):
            self.groups[pk] = {"pk": pk, "num_pk": num, "name": name, "is_superuser": False,
                               "parent": None, "parent_name": None, "attributes": {}}
        self.users = {}
        self.next_pk = 7
        self.calls = []            # (method, path)
        self.page_size = 100
        self.include_groups_obj = True
        self.fail = {}             # (method, path regex) -> status
        self.refused_passwords = set()
        self.violations = []       # requests outside the 2025.2.4 schema

    def add_user(self, username, groups=()):
        pk = self.next_pk
        self.next_pk += 1
        self.users[pk] = {"pk": pk, "username": username, "email": f"{username}@x.test", "name": username,
                          "is_active": True, "last_login": None, "groups": list(groups),
                          "attributes": {}, "path": "users", "type": "internal"}
        return pk

    # ── response objects (schema: User, UserGroup, Group, Pagination) ──

    def _user_out(self, u, include_groups=True):
        out = dict(u)
        out.update(
            is_superuser=any(self.groups[g]["is_superuser"] for g in u["groups"]),
            # groups_obj is null, not absent, when include_groups=false
            groups_obj=[dict(self.groups[g]) for g in u["groups"]]
            if include_groups and self.include_groups_obj else None,
            avatar="data:image/svg+xml;base64,", uid=f"uid-{u['pk']}",
            uuid=f"00000000-0000-0000-0000-{u['pk']:012d}",
            password_change_date="2026-12-25T00:00:00Z")
        return out

    def _group_out(self, g, include_users):
        users = [u for u in self.users.values() if g["pk"] in u["groups"]]
        return {**g, "users": [u["pk"] for u in users], "roles": [], "roles_obj": [],
                "users_obj": [{"pk": u["pk"], "username": u["username"], "name": u["name"],
                               "is_active": u["is_active"], "last_login": None, "email": u["email"],
                               "attributes": {}, "uid": f"uid-{u['pk']}"} for u in users]
                if include_users else None}

    def _page(self, request, items):
        page = int(request.url.params.get("page", 1))
        size = int(request.url.params.get("page_size", 100))
        size = min(size, self.page_size)
        chunk = items[(page - 1) * size: page * size]
        total_pages = max(1, -(-len(items) // size))
        return httpx.Response(200, json={
            "pagination": {"next": page + 1 if page < total_pages else 0, "previous": page - 1,
                           "count": len(items), "current": page, "total_pages": total_pages,
                           "start_index": (page - 1) * size + 1 if chunk else 0,
                           "end_index": (page - 1) * size + len(chunk)},
            "results": chunk})

    # ── request checks (schema: UserRequest, PatchedUserRequest, ...) ──

    def _check_user_body(self, method, path, body, required):
        extra = set(body) - USER_REQUEST_FIELDS
        missing = required - set(body)
        if extra or missing:
            self.violations.append((method, path, f"extra={sorted(extra)} missing={sorted(missing)}"))
        if "groups" in body and not all(isinstance(g, str) for g in body["groups"]):
            self.violations.append((method, path, "groups must be uuid strings"))

    def _invalid(self, body, exclude_pk=None):
        """Authentik's ValidationError body for what it would refuse, else None."""
        errors = {}
        if "email" in body and body["email"] and "@" not in body["email"]:
            errors["email"] = ["Enter a valid email address."]
        if "username" in body and any(u["username"] == body["username"] and u["pk"] != exclude_pk
                                      for u in self.users.values()):
            errors["username"] = ["This field must be unique."]
        return errors or None

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def handler(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        if request.headers.get("authorization") != "Bearer test-token":
            return httpx.Response(403, json={"detail": "Authentication credentials were not provided."})
        for (m, rx), status in self.fail.items():
            if m == method and re.fullmatch(rx, path):
                return httpx.Response(status, json={"detail": "injected"})
        body = json.loads(request.content) if request.content else {}
        not_found = httpx.Response(404, json={"detail": "No User matches the given query."})

        if path == "/api/v3/core/groups/" and method == "GET":
            include = request.url.params.get("include_users", "true") == "true"
            if include:
                self.violations.append((method, path, "group listing should not include members"))
            items = sorted(self.groups.values(), key=lambda g: g["name"])
            return self._page(request, [self._group_out(g, include) for g in items])

        m = re.fullmatch(r"/api/v3/core/groups/([^/]+)/", path)
        if m and method == "GET":
            g = self.groups.get(m.group(1))
            if g is None:
                return not_found
            return httpx.Response(200, json=self._group_out(
                g, request.url.params.get("include_users", "true") == "true"))

        m = re.fullmatch(r"/api/v3/core/groups/([^/]+)/(add_user|remove_user)/", path)
        if m and method == "POST":
            if set(body) != {"pk"} or not isinstance(body["pk"], int):
                self.violations.append((method, path, f"UserAccountRequest is {{pk: int}}, got {body}"))
            gpk, action = m.groups()
            user = self.users.get(body.get("pk"))
            if gpk not in self.groups or user is None:
                return not_found
            if action == "add_user" and gpk not in user["groups"]:
                user["groups"].append(gpk)
            if action == "remove_user" and gpk in user["groups"]:
                user["groups"].remove(gpk)
            return httpx.Response(204)

        if path == "/api/v3/core/users/" and method == "GET":
            include = request.url.params.get("include_groups", "true") == "true"
            return self._page(request, [self._user_out(u, include) for u in self.users.values()])

        if path == "/api/v3/core/users/" and method == "POST":
            self._check_user_body(method, path, body, USER_REQUEST_REQUIRED)
            invalid = self._invalid(body)
            if invalid:
                return httpx.Response(400, json=invalid)
            pk = self.add_user(body["username"], body.get("groups", []))
            self.users[pk].update({k: v for k, v in body.items() if k != "groups"})
            return httpx.Response(201, json=self._user_out(self.users[pk]))

        m = re.fullmatch(r"/api/v3/core/users/(\d+)/(set_password/)?", path)
        if m:
            user = self.users.get(int(m.group(1)))
            if user is None:
                return not_found
            if m.group(2) and method == "POST":
                if set(body) != {"password"}:
                    self.violations.append((method, path, f"UserPasswordSetRequest is {{password}}, got {set(body)}"))
                # 2025.2.4 answers a refused password with an empty 400.
                if not body.get("password") or body["password"] in self.refused_passwords:
                    return httpx.Response(400)
                return httpx.Response(204)
            if m.group(2):
                return httpx.Response(405)
            if method == "GET":
                return httpx.Response(200, json=self._user_out(
                    user, request.url.params.get("include_groups", "true") == "true"))
            if method == "PATCH":
                self._check_user_body(method, path, body, set())
                invalid = self._invalid(body, exclude_pk=user["pk"])
                if invalid:
                    return httpx.Response(400, json=invalid)
                user.update(body)
                return httpx.Response(200, json=self._user_out(user))
            if method == "DELETE":
                del self.users[user["pk"]]
                return httpx.Response(204)
        return httpx.Response(404, json={"detail": f"fake has no {method} {path}"})


@pytest.fixture
def ak(lm, monkeypatch):
    """The FastAPI client plus a FakeAuthentik wired into api.admin. Fails the
    test if admin.py sent a request outside Authentik's schema."""
    from api import admin

    fake = FakeAuthentik()
    transport = httpx.MockTransport(fake.handler)
    real_client = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        return real_client(*args, transport=transport, **kwargs)

    monkeypatch.setattr(admin, "httpx", SimpleNamespace(AsyncClient=client_factory))
    monkeypatch.setattr(admin, "AUTHENTIK_URL", "http://authentik.test")
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "test-token")
    yield SimpleNamespace(client=lm.client, fake=fake, admin=admin)
    assert fake.violations == [], fake.violations


# ── GET /api/admin/groups ────────────────────────────────────────────────────

def test_list_groups(ak):
    r = ak.client.get("/api/admin/groups")
    assert r.status_code == 200
    body = r.json()
    assert [g["name"] for g in body["groups"]] == ["Administrator", "Developer", "User"]
    assert body["count"] == 3
    assert set(body["groups"][0]) == {"pk", "name", "is_superuser", "parent_name"}


def test_list_groups_follows_pagination(ak):
    ak.fake.page_size = 2
    r = ak.client.get("/api/admin/groups")
    assert [g["name"] for g in r.json()["groups"]] == ["Administrator", "Developer", "User"]
    assert ak.fake.calls.count(("GET", "/api/v3/core/groups/")) == 2


def test_list_groups_without_token(ak, monkeypatch):
    monkeypatch.setattr(ak.admin, "AUTHENTIK_TOKEN", "")
    r = ak.client.get("/api/admin/groups")
    assert r.status_code == 503             # #289: was 200 {"available": false}
    assert "AUTHENTIK_TOKEN" in r.json()["detail"]["message"]
    assert ak.fake.calls == []


def test_list_groups_authentik_error_is_503(ak):
    # #414: the read routes answer 503 when Authentik refuses or is down (#60).
    ak.fake.fail[("GET", "/api/v3/core/groups/")] = 500
    r = ak.client.get("/api/admin/groups")
    assert r.status_code == 503
    assert r.json()["detail"]["message"] == "Authentik returned HTTP 500 reading /api/v3/core/groups/"


# ── users carry their groups ─────────────────────────────────────────────────

def test_list_users_without_token_is_unavailable_not_an_empty_list(ak, monkeypatch):
    monkeypatch.setattr(ak.admin, "AUTHENTIK_TOKEN", "")
    r = ak.client.get("/api/admin/users")
    # The same answer as oauth2-apps and auth-logs: 503 (#289), not an empty list.
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": "AUTHENTIK_TOKEN is not configured (set it under Settings)"}}
    assert ak.fake.calls == []


def test_list_users_with_token_is_available(ak):
    ak.fake.add_user("alice")
    body = ak.client.get("/api/admin/users").json()
    assert body.get("available", True) is True and len(body["users"]) == 1


def test_list_users_includes_group_names(ak):
    ak.fake.add_user("alice", [DEV_PK, ADMIN_PK])
    ak.fake.add_user("bob")
    users = {u["username"]: u for u in ak.client.get("/api/admin/users").json()["users"]}
    assert users["alice"]["group_names"] == ["Administrator", "Developer"]
    assert users["bob"]["group_names"] == []
    assert sorted(users["alice"]["groups"]) == sorted([DEV_PK, ADMIN_PK])


def test_group_names_fall_back_to_group_lookup_without_groups_obj(ak):
    ak.fake.include_groups_obj = False
    ak.fake.add_user("alice", [USER_PK])
    users = ak.client.get("/api/admin/users").json()["users"]
    assert users[0]["group_names"] == ["User"]


def test_get_user(ak):
    pk = ak.fake.add_user("alice", [DEV_PK])
    r = ak.client.get(f"/api/admin/users/{pk}")
    assert r.status_code == 200
    assert r.json()["username"] == "alice"
    assert r.json()["group_names"] == ["Developer"]


def test_get_unknown_user_is_404(ak):
    assert ak.client.get("/api/admin/users/999").status_code == 404


# ── create with groups ───────────────────────────────────────────────────────

def test_create_user_with_groups_by_name_and_pk(ak):
    r = ak.client.post("/api/admin/users", json={
        "username": "carol", "email": "carol@x.test", "password": "pw-long-enough",
        "groups": ["Developer", USER_PK]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["group_names"] == ["Developer", "User"]
    assert body["type"] == "internal"       # the Users table offers Delete by it (#607)
    assert sorted(ak.fake.users[body["pk"]]["groups"]) == sorted([DEV_PK, USER_PK])
    assert ("POST", f"/api/v3/core/groups/{DEV_PK}/add_user/") in ak.fake.calls
    assert ("POST", f"/api/v3/core/groups/{USER_PK}/add_user/") in ak.fake.calls


def test_create_user_without_groups_makes_no_group_calls(ak):
    r = ak.client.post("/api/admin/users", json={
        "username": "dave", "email": "dave@x.test", "password": "pw-long-enough"})
    assert r.status_code == 200
    assert r.json()["group_names"] == []
    assert r.json()["type"] == "internal"
    assert not [c for c in ak.fake.calls if "/groups/" in c[1]]


def test_create_user_with_unknown_group_creates_nothing(ak):
    r = ak.client.post("/api/admin/users", json={
        "username": "eve", "email": "eve@x.test", "password": "pw-long-enough",
        "groups": ["Developer", "Wizards"]})
    assert r.status_code == 400
    assert "Wizards" in r.json()["detail"]["message"]
    assert ak.fake.users == {}
    assert ak.fake.writes() == []


def test_create_user_group_failure_is_reported_and_undone(ak):
    ak.fake.fail[("POST", r"/api/v3/core/groups/.+/add_user/")] = 403
    r = ak.client.post("/api/admin/users", json={
        "username": "frank", "email": "frank@x.test", "password": "pw-long-enough",
        "groups": ["Developer"]})
    assert r.status_code == 502
    msg = r.json()["detail"]["message"]
    assert "group assignment failed" in msg and "the user was not created" in msg
    # Removed again, so creating "frank" can be retried (#60).
    assert ak.fake.users == {}


# ── update group membership ──────────────────────────────────────────────────

def test_update_groups_adds_and_removes(ak):
    pk = ak.fake.add_user("alice", [USER_PK, DEV_PK])
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": ["Administrator", "Developer"]})
    assert r.status_code == 200, r.text
    assert r.json()["group_names"] == ["Administrator", "Developer"]
    assert sorted(ak.fake.users[pk]["groups"]) == sorted([ADMIN_PK, DEV_PK])
    assert ak.fake.writes() == [
        ("POST", f"/api/v3/core/groups/{ADMIN_PK}/add_user/"),
        ("POST", f"/api/v3/core/groups/{USER_PK}/remove_user/"),
    ]


def test_update_groups_empty_list_removes_all(ak):
    pk = ak.fake.add_user("alice", [USER_PK, DEV_PK])
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": []})
    assert r.status_code == 200
    assert r.json()["group_names"] == []
    assert ak.fake.users[pk]["groups"] == []


def test_update_groups_unchanged_makes_no_writes(ak):
    pk = ak.fake.add_user("alice", [DEV_PK])
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": ["Developer"]})
    assert r.status_code == 200
    assert ak.fake.writes() == []


def test_update_fields_and_groups_together(ak):
    pk = ak.fake.add_user("alice")
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"email": "new@x.test", "groups": ["User"]})
    assert r.status_code == 200
    assert r.json()["email"] == "new@x.test"
    assert r.json()["group_names"] == ["User"]
    assert ("PATCH", f"/api/v3/core/users/{pk}/") in ak.fake.calls


def test_update_without_groups_leaves_membership(ak):
    pk = ak.fake.add_user("alice", [DEV_PK])
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"is_active": False})
    assert r.status_code == 200
    assert r.json()["group_names"] == ["Developer"]
    assert not [c for c in ak.fake.calls if "/groups/" in c[1]]


def test_update_unknown_group_changes_nothing(ak):
    pk = ak.fake.add_user("alice", [DEV_PK])
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"email": "new@x.test", "groups": ["Nope"]})
    assert r.status_code == 400
    assert ak.fake.writes() == []
    assert ak.fake.users[pk]["email"] == "alice@x.test"


def test_update_with_no_fields_is_400(ak):
    pk = ak.fake.add_user("alice")
    assert ak.client.patch(f"/api/admin/users/{pk}", json={}).status_code == 400


def test_update_unknown_user_is_404(ak):
    assert ak.client.patch("/api/admin/users/999", json={"groups": ["User"]}).status_code == 404


# ── bootstrap: the RBAC blueprint ────────────────────────────────────────────

def test_rbac_blueprint_defines_the_three_roles():
    bp = yaml.safe_load((REPO / "configs/authentik/blueprints/kovati-rbac-groups.yaml").read_text(encoding="utf-8"))
    assert bp["version"] == 1
    entries = bp["entries"]
    assert {e["identifiers"]["name"] for e in entries} == {"Administrator", "Developer", "User"}
    for e in entries:
        assert e["model"] == "authentik_core.group"
        # created == create-if-missing; never overwrites edits made in Authentik.
        assert e["state"] == "created"
        assert e["attrs"]["is_superuser"] is False


def test_blueprint_dir_is_mounted_into_authentik():
    compose = yaml.safe_load((REPO / "docker/compose.auth.yml").read_text(encoding="utf-8"))
    mount = "../configs/authentik/blueprints:/blueprints/custom:ro"
    for svc in ("authentik", "authentik-worker"):
        assert mount in compose["services"][svc]["volumes"], svc


def test_token_falls_back_to_docker_env(monkeypatch, tmp_path):
    """A token saved on the Settings page (docker/.env) applies without a restart."""
    from api import admin
    env_file = tmp_path / ".env"
    env_file.write_text("AUTHENTIK_TOKEN=from-dotenv\n")
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "")
    monkeypatch.setenv("ENV_FILE", str(env_file))
    assert admin._token() == "from-dotenv"
    assert admin._auth_headers() == {"Authorization": "Bearer from-dotenv"}

    # docker/.env wins over the start-up environment, as in traces.py: a token
    # changed on the Settings page applies without a recreate (#289).
    monkeypatch.setattr(admin, "AUTHENTIK_TOKEN", "from-environment")
    assert admin._token() == "from-dotenv"

    env_file.write_text("AUTHENTIK_TOKEN=rotated\n")
    assert admin._token() == "rotated"

    env_file.write_text("AUTHENTIK_TOKEN=\n")          # cleared in Settings
    assert admin._token() == ""

    env_file.write_text("OTHER=1\n")                   # key absent: environment
    assert admin._token() == "from-environment"


# ── #60: the user admin code against Authentik 2025.2.4 ──────────────────────

def _compose_authentik_tags():
    compose = yaml.safe_load((REPO / "docker/compose.auth.yml").read_text(encoding="utf-8"))
    tags = set()
    for svc in ("authentik", "authentik-worker"):
        m = re.search(r"\$\{AUTHENTIK_TAG:-([^}]+)\}", compose["services"][svc]["image"])
        assert m, compose["services"][svc]["image"]
        tags.add(m.group(1))
    return tags


def test_fake_follows_the_pinned_authentik():
    """The fake above follows one release's schema; a new pin needs a re-check."""
    assert _compose_authentik_tags() == {AUTHENTIK_VERSION}, (
        "docker/compose.auth.yml pins another Authentik: check FakeAuthentik against "
        "that release's schema.yml, then update AUTHENTIK_VERSION")
    example = (REPO / "docker/.env.example").read_text(encoding="utf-8")
    assert f"AUTHENTIK_TAG={AUTHENTIK_VERSION}" in example


def test_full_crud_cycle(ak):
    """The issue's create / update / deactivate / delete cycle, against the fake."""
    r = ak.client.post("/api/admin/users", json={
        "username": "cycle", "email": "cycle@x.test", "password": "pw-long-enough",
        "name": "Cycle User", "groups": ["User"]})
    assert r.status_code == 200, r.text
    pk = r.json()["pk"]
    assert r.json()["group_names"] == ["User"]
    assert ("POST", f"/api/v3/core/users/{pk}/set_password/") in ak.fake.calls

    listed = {u["pk"]: u for u in ak.client.get("/api/admin/users").json()["users"]}
    assert listed[pk]["username"] == "cycle" and listed[pk]["name"] == "Cycle User"

    r = ak.client.patch(f"/api/admin/users/{pk}", json={"email": "c2@x.test", "name": "C2"})
    assert r.status_code == 200 and r.json()["email"] == "c2@x.test" and r.json()["name"] == "C2"

    r = ak.client.patch(f"/api/admin/users/{pk}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert ak.fake.users[pk]["is_active"] is False

    r = ak.client.delete(f"/api/admin/users/{pk}")
    assert r.status_code == 200 and r.json() == {"status": "deleted", "user_id": pk}
    assert pk not in ak.fake.users
    assert ak.client.get(f"/api/admin/users/{pk}").status_code == 404


def test_users_and_user_ask_for_groups_obj(ak):
    pk = ak.fake.add_user("alice")
    seen = []
    handler = ak.fake.handler

    def spy(request):
        if request.url.path.startswith("/api/v3/core/users/") and request.method == "GET":
            seen.append(request.url.params.get("include_groups"))
        return handler(request)
    ak.fake.handler = spy
    ak.admin.httpx = SimpleNamespace(AsyncClient=lambda *a, **k: httpx.AsyncClient(
        *a, transport=httpx.MockTransport(spy), **k))
    ak.client.get("/api/admin/users")
    ak.client.get(f"/api/admin/users/{pk}")
    assert seen == ["true", "true"]


def test_users_follow_authentik_pagination(ak):
    for i in range(5):
        ak.fake.add_user(f"u{i}")
    ak.fake.page_size = 2                   # Authentik caps page_size; next is 0 on the last page
    body = ak.client.get("/api/admin/users").json()
    assert sorted(u["username"] for u in body["users"]) == [f"u{i}" for i in range(5)]
    assert ak.fake.calls.count(("GET", "/api/v3/core/users/")) == 3


def test_create_duplicate_username_is_400_with_authentiks_errors(ak):
    ak.fake.add_user("taken")
    r = ak.client.post("/api/admin/users", json={
        "username": "taken", "email": "t@x.test", "password": "pw-long-enough"})
    assert r.status_code == 400
    assert r.json() == {"detail": {
        "message": "Authentik refused the new user: username: This field must be unique.",
        "errors": [{"loc": ["body", "username"], "msg": "This field must be unique.", "type": "authentik"}]}}
    assert ak.fake.writes() == [("POST", "/api/v3/core/users/")]


def test_create_bad_email_is_400(ak):
    r = ak.client.post("/api/admin/users", json={
        "username": "bad", "email": "not-an-address", "password": "pw-long-enough"})
    assert r.status_code == 400
    assert r.json()["detail"]["errors"][0]["loc"] == ["body", "email"]
    assert ak.fake.users == {}


def test_create_refused_password_is_400_and_creates_nothing(ak):
    ak.fake.refused_passwords.add("password")
    r = ak.client.post("/api/admin/users", json={
        "username": "weak", "email": "w@x.test", "password": "password"})
    assert r.status_code == 400
    assert r.json()["detail"]["message"] == (
        "Could not finish creating the user: Authentik refused the password; the user was not created")
    assert ak.fake.users == {}
    assert ak.fake.writes()[-1][0] == "DELETE"
    # The same username works on the next try.
    r = ak.client.post("/api/admin/users", json={
        "username": "weak", "email": "w@x.test", "password": "better-pass-phrase"})
    assert r.status_code == 200


def test_create_says_so_when_the_half_created_user_stays(ak):
    ak.fake.refused_passwords.add("password")
    ak.fake.fail[("DELETE", r"/api/v3/core/users/\d+/")] = 403
    r = ak.client.post("/api/admin/users", json={
        "username": "stuck", "email": "s@x.test", "password": "password"})
    assert r.status_code == 400
    msg = r.json()["detail"]["message"]
    assert "could not be removed; delete it in Authentik" in msg
    assert [u["username"] for u in ak.fake.users.values()] == ["stuck"]


def test_create_password_endpoint_error_is_502_and_undone(ak):
    ak.fake.fail[("POST", r"/api/v3/core/users/\d+/set_password/")] = 500
    r = ak.client.post("/api/admin/users", json={
        "username": "p5", "email": "p5@x.test", "password": "pw-long-enough"})
    assert r.status_code == 502
    assert "Authentik returned HTTP 500 setting the password" in r.json()["detail"]["message"]
    assert ak.fake.users == {}


def test_create_with_a_token_authentik_rejects_is_502(ak, monkeypatch):
    monkeypatch.setattr(ak.admin, "AUTHENTIK_TOKEN", "wrong")
    monkeypatch.setenv("ENV_FILE", "no-such.env")
    r = ak.client.post("/api/admin/users", json={
        "username": "x", "email": "x@x.test", "password": "pw-long-enough"})
    assert r.status_code == 502
    assert r.json()["detail"]["message"] == "Authentik rejected the API token creating the user (HTTP 403)"


def test_update_fields_of_unknown_user_is_404(ak):
    # Only fields, no groups: the 404 comes from Authentik's PATCH (was a 502).
    r = ak.client.patch("/api/admin/users/999", json={"email": "n@x.test"})
    assert r.status_code == 404
    assert r.json() == {"detail": {"message": "User 999 not found"}}


def test_update_bad_email_is_400_and_changes_nothing(ak):
    pk = ak.fake.add_user("alice")
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"email": "nope"})
    assert r.status_code == 400
    assert r.json()["detail"]["errors"] == [
        {"loc": ["body", "email"], "msg": "Enter a valid email address.", "type": "authentik"}]
    assert ak.fake.users[pk]["email"] == "alice@x.test"


def test_delete_unknown_user_is_404(ak):
    assert ak.client.delete("/api/admin/users/999").status_code == 404
    assert ak.fake.writes() == []


# ── #607: service accounts are not deleted from the Admin page ───────────────

@pytest.mark.parametrize("kind", ["service_account", "internal_service_account"])
@pytest.mark.parametrize("superuser", [False, True])
def test_delete_refuses_a_service_account(ak, kind, superuser):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    ak.fake.add_user("boss", [ADMIN_PK])          # so the last-admin guard is not what refuses
    pk = ak.fake.add_user("app", [ADMIN_PK] if superuser else [])
    ak.fake.users[pk]["type"] = kind

    r = ak.client.delete(f"/api/admin/users/{pk}")

    assert r.status_code == 409, r.text
    assert r.json() == {"detail": {"message": (
        f"User {pk} is a service account, used by an app rather than a person, "
        "so it cannot be deleted here; delete it in Authentik if you are sure")}}
    assert pk in ak.fake.users
    assert ak.fake.writes() == []


@pytest.mark.parametrize("kind", ["missing", None, "", "robot"])
def test_delete_refuses_an_account_of_unknown_type(ak, kind):
    pk = ak.fake.add_user("mystery")
    if kind == "missing":
        del ak.fake.users[pk]["type"]             # optional in the User schema
    else:
        ak.fake.users[pk]["type"] = kind

    r = ak.client.delete(f"/api/admin/users/{pk}")

    assert r.status_code == 409, r.text
    assert "did not report a known account type" in r.json()["detail"]["message"]
    assert pk in ak.fake.users
    assert ak.fake.writes() == []


@pytest.mark.parametrize("kind", ["internal", "external"])
def test_delete_removes_a_persons_account(ak, kind):
    pk = ak.fake.add_user("alice")
    ak.fake.users[pk]["type"] = kind

    r = ak.client.delete(f"/api/admin/users/{pk}")

    assert r.status_code == 200, r.text
    assert r.json() == {"status": "deleted", "user_id": pk}
    assert ak.fake.users == {}


def test_list_users_reports_the_account_type(ak):
    """The Users table reads ``type`` to mark service accounts."""
    pk = ak.fake.add_user("app")
    ak.fake.users[pk]["type"] = "internal_service_account"
    assert ak.client.get("/api/admin/users").json()["users"][0]["type"] == "internal_service_account"


@pytest.mark.parametrize("method, path, body", [
    ("get", "/api/admin/users/7", None),
    ("post", "/api/admin/users", {"username": "u", "email": "u@x.test", "password": "pw-long-enough"}),
    ("patch", "/api/admin/users/7", {"name": "n"}),
    ("delete", "/api/admin/users/7", None),
])
def test_every_user_route_is_503_without_a_token(ak, monkeypatch, method, path, body):
    monkeypatch.setattr(ak.admin, "AUTHENTIK_TOKEN", "")
    monkeypatch.setenv("ENV_FILE", "no-such.env")
    r = getattr(ak.client, method)(path, **({"json": body} if body else {}))
    assert r.status_code == 503
    assert r.json() == {"detail": {"message": "AUTHENTIK_TOKEN is not configured (set it under Settings)"}}
    assert ak.fake.calls == []


def test_reads_with_a_token_authentik_rejects_are_503(ak, monkeypatch):
    monkeypatch.setattr(ak.admin, "AUTHENTIK_TOKEN", "wrong")
    monkeypatch.setenv("ENV_FILE", "no-such.env")
    r = ak.client.get("/api/admin/users")
    assert r.status_code == 503
    assert r.json()["detail"]["message"] == "Authentik rejected the API token reading /api/v3/core/users/ (HTTP 403)"
    assert ak.client.get("/api/admin/groups").status_code == 503
    assert ak.client.get("/api/admin/users/7").status_code == 503


SECRET = "internal-authentik-7c1e:9000"


def _refuse(*args, **kwargs):
    raise httpx.ConnectError(f"refused at http://{SECRET}")


class _Refusing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    get = post = patch = delete = staticmethod(lambda *a, **k: _arefuse())


async def _arefuse():
    _refuse()


@pytest.mark.parametrize("method, path, body, status", [
    ("get", "/api/admin/users", None, 503),
    ("get", "/api/admin/groups", None, 503),
    ("get", "/api/admin/users/7", None, 503),
    ("post", "/api/admin/users", {"username": "u", "email": "u@x.test", "password": "pw-long-enough"}, 502),
    ("patch", "/api/admin/users/7", {"name": "n"}, 502),
    ("delete", "/api/admin/users/7", None, 502),
])
def test_authentik_unreachable(ak, monkeypatch, caplog, method, path, body, status):
    """Reads: 503 (#414). Writes: 502, as promote/demote. The URL goes to the log only."""
    monkeypatch.setattr(ak.admin, "httpx", SimpleNamespace(AsyncClient=lambda *a, **k: _Refusing()))
    with caplog.at_level(logging.ERROR, logger="api.admin"):
        r = getattr(ak.client, method)(path, **({"json": body} if body else {}))
    assert r.status_code == status, r.text
    assert r.json() == {"detail": {"message": "Authentik is unreachable"}
                        if status == 503 else {"message": "Authentik is unreachable; see the loadout-manager log"}}
    assert SECRET not in r.text and SECRET in caplog.text


def _wrap_handler(ak, wrapper):
    """Route admin.py's requests through ``wrapper(request, handler)``."""
    handler = ak.fake.handler
    transport = httpx.MockTransport(lambda request: wrapper(request, handler))
    real = httpx.AsyncClient
    ak.admin.httpx = SimpleNamespace(AsyncClient=lambda *a, **k: real(*a, transport=transport, **k))


@pytest.mark.parametrize("failure", ["http500", "timeout"])
def test_create_reports_success_when_only_the_read_back_fails(ak, failure):
    """Review of #573: the user exists with its password and groups; a failed
    final GET must not turn that into a 502 (a retry would say "username taken")."""
    def wrapper(request, handler):
        if request.method == "GET" and re.fullmatch(r"/api/v3/core/users/\d+/", request.url.path):
            if failure == "timeout":
                raise httpx.ReadTimeout("read timed out", request=request)
            return httpx.Response(500)
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.post("/api/admin/users", json={
        "username": "late", "email": "late@x.test", "password": "pw-long-enough",
        "groups": ["Developer", USER_PK]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["username"] == "late"
    assert body["type"] == "internal"
    assert body["group_names"] == ["Developer", "User"]
    assert sorted(body["groups"]) == sorted([DEV_PK, USER_PK])
    assert sorted(ak.fake.users[body["pk"]]["groups"]) == sorted([DEV_PK, USER_PK])
    assert not [c for c in ak.fake.calls if c[0] == "DELETE"]


def test_create_request_timeout_says_the_user_may_exist(ak, caplog):
    """Review of #573: Authentik made the user but the answer never came. There
    is no pk to roll back, so the message tells the admin to check Authentik."""
    def wrapper(request, handler):
        if request.method == "POST" and request.url.path == "/api/v3/core/users/":
            handler(request)                    # Authentik creates the user...
            raise httpx.ReadTimeout("read timed out", request=request)   # ...the answer is lost
        return handler(request)
    _wrap_handler(ak, wrapper)
    with caplog.at_level(logging.ERROR, logger="api.admin"):
        r = ak.client.post("/api/admin/users", json={
            "username": "ghost", "email": "g@x.test", "password": "pw-long-enough"})
    assert r.status_code == 502
    msg = r.json()["detail"]["message"]
    assert "'ghost' may have been created anyway without a password" in msg
    assert "Check Directory > Users in Authentik" in msg
    assert "authentik.test" not in r.text and "read timed out" in caplog.text
    assert [u["username"] for u in ak.fake.users.values()] == ["ghost"]
    assert not [c for c in ak.fake.calls if "set_password" in c[1]]


def test_create_says_the_user_stays_when_the_cleanup_cannot_reach_authentik(ak, caplog):
    def wrapper(request, handler):
        if request.method == "DELETE":
            raise httpx.ConnectError(f"refused at http://{SECRET}")
        if request.url.path.endswith("/set_password/"):
            return httpx.Response(500)
        return handler(request)
    _wrap_handler(ak, wrapper)
    with caplog.at_level(logging.ERROR, logger="api.admin"):
        r = ak.client.post("/api/admin/users", json={
            "username": "half", "email": "half@x.test", "password": "pw-long-enough"})
    assert r.status_code == 502, r.text
    assert "could not be removed; delete it in Authentik" in r.json()["detail"]["message"]
    assert SECRET not in r.text and SECRET in caplog.text


@pytest.mark.parametrize("answer, status, needle", [
    (500, 502, "updating the user"),
    (404, 404, "not found"),
])
def test_update_reports_what_authentik_answered(ak, answer, status, needle):
    pk = ak.fake.add_user("u")
    ak.fake.fail[("PATCH", r"/api/v3/core/users/\d+/")] = answer
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"name": "n"})
    assert r.status_code == status, r.text
    assert needle in r.json()["detail"]["message"]


# ── update: a group change that fails after the fields were saved ────────────

def test_update_group_failure_says_the_fields_were_saved(ak):
    pk = ak.fake.add_user("alice")
    ak.fake.fail[("POST", r"/api/v3/core/groups/.+/add_user/")] = 403
    r = ak.client.patch(f"/api/admin/users/{pk}",
                        json={"email": "new@x.test", "is_active": False, "groups": ["User"]})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith("Saved the email and active state, but changing the groups failed: ")
    assert "add_user failed" in detail["message"]
    assert detail["message"].endswith("; the groups were not changed; reload the users to see the saved values")
    assert detail["saved"] == ["email", "is_active"]
    assert detail["group_changes_made"] == 0 and detail["last_change_unknown"] is False
    # The fields really were saved; the groups really were not.
    assert ak.fake.users[pk]["email"] == "new@x.test"
    assert ak.fake.users[pk]["groups"] == []


def test_update_groups_only_refused_says_nothing_changed(ak):
    pk = ak.fake.add_user("alice")
    ak.fake.fail[("POST", r"/api/v3/core/groups/.+/add_user/")] = 403
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": ["User"]})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith("Changing the groups failed: ")
    assert detail["message"].endswith("; the groups were not changed")
    assert detail["saved"] == [] and detail["last_change_unknown"] is False


def test_update_groups_refusal_counts_the_changes_made(ak):
    pk = ak.fake.add_user("alice", [DEV_PK])
    ak.fake.fail[("POST", r"/api/v3/core/groups/.+/remove_user/")] = 403
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": ["User"]})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith("Changing the groups failed: ")
    assert detail["message"].endswith(
        "; 1 group change(s) were made before it; reload the users to see their groups now")
    assert detail["saved"] == [] and detail["group_changes_made"] == 1
    assert detail["last_change_unknown"] is False
    assert sorted(ak.fake.users[pk]["groups"]) == sorted([DEV_PK, USER_PK])


def test_update_group_call_unreachable_says_the_fields_were_saved(ak, caplog):
    def wrapper(request, handler):
        if request.url.path.endswith("/add_user/"):
            raise httpx.ConnectError(f"refused at http://{SECRET}")
        return handler(request)
    _wrap_handler(ak, wrapper)
    pk = ak.fake.add_user("alice")
    with caplog.at_level(logging.ERROR, logger="api.admin"):
        r = ak.client.patch(f"/api/admin/users/{pk}", json={"name": "Alice", "groups": ["User"]})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith("Saved the name, but changing the groups failed: Authentik is unreachable")
    assert "the groups were not changed" in detail["message"]
    assert detail["saved"] == ["name"] and detail["last_change_unknown"] is False
    assert ak.fake.users[pk]["name"] == "Alice"
    assert SECRET not in r.text and SECRET in caplog.text


def _applied_then(answer):
    """A wrapper that lets add_user change the fake, then loses its answer."""
    def wrapper(request, handler):
        if request.url.path.endswith("/add_user/"):
            handler(request)
            if answer == "timeout":
                raise httpx.ReadTimeout(f"read timed out at http://{SECRET}", request=request)
            return httpx.Response(answer)
        return handler(request)
    return wrapper


@pytest.mark.parametrize("answer", ["timeout", 504])
def test_update_group_change_applied_but_unanswered_may_have_been_made(ak, caplog, answer):
    _wrap_handler(ak, _applied_then(answer))
    pk = ak.fake.add_user("alice")
    with caplog.at_level(logging.ERROR, logger="api.admin"):
        r = ak.client.patch(f"/api/admin/users/{pk}", json={"name": "A", "groups": ["User"]})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith("Saved the name, but changing the groups failed: ")
    assert detail["message"].endswith(
        "; the group change that failed may have been made anyway; reload the users to see their groups now")
    assert "not changed" not in detail["message"]
    assert detail["last_change_unknown"] is True and detail["group_changes_made"] == 0
    # It was made: the answer said "may", not "not changed".
    assert ak.fake.users[pk]["groups"] == [USER_PK]
    assert SECRET not in r.text
    if answer == "timeout":
        assert "Authentik did not answer" in detail["message"] and SECRET in caplog.text


def test_update_unanswered_change_after_others_says_it_may_count_too(ak):
    def wrapper(request, handler):
        if request.url.path.endswith("/remove_user/"):
            handler(request)
            raise httpx.ReadTimeout("read timed out", request=request)
        return handler(request)
    _wrap_handler(ak, wrapper)
    pk = ak.fake.add_user("alice", [DEV_PK])
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": ["User"]})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].endswith("; 1 group change(s) were made, and the one that failed "
                                      "may have been made too; reload the users to see their groups now")
    assert detail["group_changes_made"] == 1 and detail["last_change_unknown"] is True
    assert ak.fake.users[pk]["groups"] == [USER_PK]      # both changes were made


def test_update_reread_failure_says_everything_was_saved(ak):
    pk = ak.fake.add_user("alice")
    group_calls = []

    def wrapper(request, handler):
        if request.url.path.endswith("/add_user/"):
            group_calls.append(request.url.path)
        elif group_calls and request.method == "GET" and request.url.path == f"/api/v3/core/users/{pk}/":
            return httpx.Response(500, json={"detail": "injected"})
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"email": "new@x.test", "groups": ["User"]})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith("Saved the email and the groups, but could not read the user back: ")
    assert detail["saved"] == ["email", "groups"]
    assert ak.fake.users[pk]["groups"] == [USER_PK]


def test_update_reread_that_is_not_authentiks_says_everything_was_saved(ak):
    pk = ak.fake.add_user("alice")
    group_calls = []

    def wrapper(request, handler):
        if request.url.path.endswith("/add_user/"):
            group_calls.append(request.url.path)
        elif group_calls and request.method == "GET" and request.url.path == f"/api/v3/core/users/{pk}/":
            return httpx.Response(200, text="<html>proxy page</html>")
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"name": "A", "groups": ["User"]})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"] == ("Saved the name and the groups, but could not read the user back: "
                                 f"Authentik returned no usable data reading user {pk}; {_CHECK_URL}; reload the users")
    assert detail["saved"] == ["name", "groups"]


# ── A 200 that is not Authentik's: AUTHENTIK_URL leads somewhere else ────────

_CHECK_URL = "check that AUTHENTIK_URL leads to Authentik itself"
_ODD_LISTS = {
    "a page": {"text": f"<html>sign in at {SECRET}</html>"},
    "a list": {"json": []},
    "an empty object": {"json": {}},
    "no list": {"json": {"results": {"a": 1}}},
    "not objects": {"json": {"results": ["a", 1]}},
}
_LISTS = [("/api/admin/users", "/api/v3/core/users/"), ("/api/admin/groups", "/api/v3/core/groups/"),
          ("/api/admin/oauth2-apps", "/api/v3/providers/oauth2/"), ("/api/admin/auth-logs", "/api/v3/events/events/")]


def _answer(ak, method, suffix, **answer):
    """Authentik's answer to these requests is replaced, after the fake has acted."""
    def wrapper(request, handler):
        if request.method == method and request.url.path.endswith(suffix):
            handler(request)
            return httpx.Response(200, **answer)
        return handler(request)
    _wrap_handler(ak, wrapper)


@pytest.mark.parametrize("path, upstream", _LISTS, ids=[p for p, _ in _LISTS])
@pytest.mark.parametrize("answer", _ODD_LISTS.values(), ids=_ODD_LISTS)
def test_a_list_that_is_not_authentiks_is_not_empty_nor_unreachable(ak, caplog, path, upstream, answer):
    _answer(ak, "GET", upstream, **answer)
    with caplog.at_level(logging.WARNING, logger="api.admin"):
        r = ak.client.get(path)
    assert r.status_code == 503, r.text
    message = r.json()["detail"]["message"]
    assert message.startswith("Authentik returned no usable data reading ") and message.endswith(_CHECK_URL)
    assert "HTTP 200" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("path, upstream", _LISTS, ids=[p for p, _ in _LISTS])
def test_an_error_of_our_own_is_not_called_unreachable(ak, monkeypatch, path, upstream):
    _answer(ak, "GET", upstream, json={"results": []})
    def bug(*_a, **_kw):
        raise RuntimeError(SECRET)
    monkeypatch.setattr(ak.admin, "_data", bug)
    r = ak.client.get(path)
    assert r.status_code == 500 and "see the loadout-manager log" in r.json()["detail"]["message"]
    assert SECRET not in r.text


@pytest.mark.parametrize("path, row", [
    ("/api/admin/groups", {"pk": DEV_PK}), ("/api/admin/users", {"username": "no pk"}),
    ("/api/admin/users", {"pk": 1, "groups_obj": ["x"]}), ("/api/admin/users", {"pk": 1, "groups": 5}),
])
def test_a_row_without_what_is_needed_is_not_shown(ak, path, row):
    _answer(ak, "GET", dict(_LISTS)[path], json={"results": [row]})
    r = ak.client.get(path)
    assert r.status_code == 503 and _CHECK_URL in r.json()["detail"]["message"]


def test_auth_events_with_odd_fields_are_still_listed(ak):
    _answer(ak, "GET", "/events/events/", json={"pagination": None, "results": [
        {"created": 5, "action": "login", "context": "x", "user": "y"},
        {"created": "2026-12-01", "context": {"authorized_application": "z", "username": "alice"}}]})
    r = ak.client.get("/api/admin/auth-logs")
    assert r.status_code == 200, r.text
    assert {e["user"] for e in r.json()["logs"]} == {None, "alice"} and r.json()["total"] == 0
    _answer(ak, "GET", "/events/events/", json={"pagination": {"count": "many"}, "results": []})
    assert ak.client.get("/api/admin/auth-logs").status_code == 503


@pytest.mark.parametrize("answer", [{"text": "<html>"}, {"json": {}}, {"json": [1]}], ids=["page", "{}", "list"])
@pytest.mark.parametrize("method, path, status", [
    ("GET", "", 503), ("DELETE", "", 502), ("POST", "/promote", 502), ("POST", "/demote", 502)])
def test_a_user_that_is_not_authentiks_changes_nothing(ak, answer, method, path, status):
    pk = ak.fake.add_user("alice")
    _answer(ak, "GET", f"/core/users/{pk}/", **answer)
    r = ak.client.request(method, f"/api/admin/users/{pk}{path}")
    assert r.status_code == status, r.text
    assert r.json()["detail"]["message"] == f"Authentik returned no usable data reading user {pk}; {_CHECK_URL}"
    assert ak.fake.writes() == [] and pk in ak.fake.users


@pytest.mark.parametrize("answer", [{"text": "<html>"}, {"json": {}}, {"json": [1]}], ids=["page", "{}", "list"])
def test_junk_after_a_write_is_not_shown_as_the_user(ak, answer):
    pk = ak.fake.add_user("alice")
    _answer(ak, "PATCH", f"/core/users/{pk}/", **answer)
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"name": "Alice"})
    detail = r.json()["detail"]
    assert r.status_code == 502 and _CHECK_URL in detail["message"] and _UNKNOWN in detail["message"]
    assert detail["outcome_unknown"] is True

    _answer(ak, "POST", "/core/users/", **answer)
    r = ak.client.post("/api/admin/users", json={
        "username": "bob", "email": "bob@x.test", "password": "pw-long-enough"})
    message = r.json()["detail"]["message"]
    assert r.status_code == 502 and _CHECK_URL in message and "'bob' may have been created" in message


def test_a_proxys_page_after_a_step_of_a_create_is_not_success(ak):
    body = {"username": "bob", "email": "bob@x.test", "password": "pw-long-enough", "groups": ["User"]}
    for suffix in ("/add_user/", "/set_password/"):
        _answer(ak, "POST", suffix, text="<html>")
        r = ak.client.post("/api/admin/users", json=body)
        message = r.json()["detail"]["message"]
        assert r.status_code == 502 and _CHECK_URL in message and message.endswith("; the user was not created")
        assert ak.fake.users == {}


@pytest.mark.parametrize("made", [True, False], ids=["made", "not made"])
@pytest.mark.parametrize("method, path, body, suffix", [
    ("PATCH", "", {"groups": ["User"]}, "/add_user/"), ("POST", "/promote", None, "/add_user/"),
    ("DELETE", "", None, None)])
def test_a_proxys_page_after_a_write_leaves_the_outcome_open(ak, method, path, body, suffix, made):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    pk = ak.fake.add_user("alice")
    upstream = suffix or f"/core/users/{pk}/"

    def wrapper(request, handler):
        if request.method == ("POST" if suffix else method) and request.url.path.endswith(upstream):
            if made:
                handler(request)
            return httpx.Response(200, text=f"<html>{SECRET}</html>")
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.request(method, f"/api/admin/users/{pk}{path}", json=body)
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert _CHECK_URL in detail["message"] and detail["outcome_unknown"] is True and SECRET not in r.text


@pytest.mark.parametrize("method, status", [("GET", 503), ("PATCH", 502), ("DELETE", 502)])
def test_a_redirect_names_the_setting_and_changed_nothing(ak, method, status):
    pk = ak.fake.add_user("alice")
    _wrap_handler(ak, lambda request, handler: httpx.Response(302, headers={"location": f"http://{SECRET}"})
                  if request.method == method else handler(request))
    r = ak.client.request(method, f"/api/admin/users/{pk}", json={"name": "A"} if method == "PATCH" else None)
    detail = r.json()["detail"]
    assert r.status_code == status and "HTTP 302" in detail["message"] and _CHECK_URL in detail["message"]
    assert "outcome_unknown" not in detail and SECRET not in r.text


def test_group_members_that_are_not_authentiks_are_not_called_the_last_admin(ak):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    pk = ak.fake.add_user("alice", [ADMIN_PK])
    ak.fake.add_user("other", [ADMIN_PK])
    _answer(ak, "GET", f"/core/groups/{ADMIN_PK}/", json={})
    r = ak.client.post(f"/api/admin/users/{pk}/demote")
    assert r.status_code == 502 and _CHECK_URL in r.json()["detail"]["message"]
    assert ak.fake.users[pk]["groups"] == [ADMIN_PK]


# ── A write that gets no answer: the change may have been made ───────────────

_UNKNOWN = "It is not known whether the change was made"


def _lose_answer(method, suffix, error=httpx.ReadTimeout, apply=True):
    """A wrapper that fails the matching request with ``error``, after the fake
    has acted on it when ``apply``."""
    def wrapper(request, handler):
        if request.method == method and request.url.path.endswith(suffix):
            if apply:
                handler(request)
            raise error(f"failed at http://{SECRET}", request=request)
        return handler(request)
    return wrapper


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError])
def test_update_fields_sent_but_unanswered_is_not_called_unreachable(ak, caplog, error):
    pk = ak.fake.add_user("alice")
    _wrap_handler(ak, _lose_answer("PATCH", f"/users/{pk}/", error))
    with caplog.at_level(logging.ERROR, logger="api.admin"):
        r = ak.client.patch(f"/api/admin/users/{pk}", json={"name": "Alice"})
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"] == (f"Authentik did not answer; see the loadout-manager log. {_UNKNOWN}; "
                                 "reload the users to see how they are now")
    assert detail["outcome_unknown"] is True
    assert ak.fake.users[pk]["name"] == "Alice"      # it was saved
    assert SECRET not in r.text and SECRET in caplog.text


def test_update_unanswered_fields_say_the_groups_were_not_changed(ak):
    pk = ak.fake.add_user("alice")
    _wrap_handler(ak, _lose_answer("PATCH", f"/users/{pk}/"))
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"name": "Alice", "groups": ["User"]})
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["message"].endswith(
        f"{_UNKNOWN}; the groups were not changed; reload the users to see how they are now")
    assert ak.fake.users[pk]["groups"] == []


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
def test_update_that_never_connected_stays_unreachable(ak, error):
    pk = ak.fake.add_user("alice")
    _wrap_handler(ak, _lose_answer("PATCH", f"/users/{pk}/", error, apply=False))
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"name": "Alice"})
    assert r.status_code == 502, r.text
    assert r.json() == {"detail": {"message": "Authentik is unreachable; see the loadout-manager log"}}


def test_delete_sent_but_unanswered_says_it_is_not_known(ak):
    pk = ak.fake.add_user("alice")
    _wrap_handler(ak, _lose_answer("DELETE", f"/users/{pk}/"))
    r = ak.client.delete(f"/api/admin/users/{pk}")
    assert r.status_code == 502, r.text
    assert _UNKNOWN in r.json()["detail"]["message"]
    assert r.json()["detail"]["outcome_unknown"] is True
    assert pk not in ak.fake.users


@pytest.mark.parametrize("action, start", [("promote", []), ("demote", [ADMIN_PK])])
def test_role_change_sent_but_unanswered_says_it_is_not_known(ak, action, start):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    ak.fake.add_user("other", [ADMIN_PK])
    pk = ak.fake.add_user("alice", start)
    _wrap_handler(ak, _lose_answer("POST", "_user/"))
    r = ak.client.post(f"/api/admin/users/{pk}/{action}")
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert _UNKNOWN in detail["message"] and "unreachable" not in detail["message"]
    assert detail["outcome_unknown"] is True
    assert ak.fake.users[pk]["groups"] == ([ADMIN_PK] if action == "promote" else [])


def test_demote_that_loses_the_connection_part_way_counts_the_changes_made(ak):
    for pk in (ADMIN_PK, DEV_PK):
        ak.fake.groups[pk]["is_superuser"] = True
    ak.fake.add_user("other", [ADMIN_PK])
    pk = ak.fake.add_user("alice", [ADMIN_PK, DEV_PK])
    removals = []

    def wrapper(request, handler):
        if request.url.path.endswith("/remove_user/"):
            removals.append(request.url.path)
            if len(removals) == 2:
                raise httpx.ConnectError("refused", request=request)
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.post(f"/api/admin/users/{pk}/demote")
    assert r.status_code == 502, r.text
    assert r.json()["detail"]["message"] == (
        "Authentik is unreachable; see the loadout-manager log; 1 group change(s) were made before it, "
        "so the change may be partial; reload the users to see how they are now")


@pytest.mark.parametrize("action, start", [("promote", []), ("demote", [ADMIN_PK])])
def test_role_change_whose_read_back_fails_says_the_groups_were_changed(ak, action, start):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    ak.fake.add_user("other", [ADMIN_PK])
    pk = ak.fake.add_user("alice", start)
    changed = []

    def wrapper(request, handler):
        if request.url.path.endswith("_user/"):
            changed.append(request.url.path)
        elif changed and request.url.path == f"/api/v3/core/users/{pk}/":
            raise httpx.ReadTimeout("read timed out", request=request)
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.post(f"/api/admin/users/{pk}/{action}")
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith("The groups were changed, but the user could not be read back")
    assert detail["saved"] == ["groups"] and detail["outcome_unknown"] is True


@pytest.mark.parametrize("suffix, body", [("/set_password/", {}), ("/add_user/", {"groups": ["User"]})])
def test_create_does_not_call_an_unanswered_step_unreachable(ak, suffix, body):
    _wrap_handler(ak, _lose_answer("POST", suffix))
    r = ak.client.post("/api/admin/users", json={
        "username": "slow", "email": "slow@x.test", "password": "pw-long-enough", **body})
    assert r.status_code == 502, r.text
    msg = r.json()["detail"]["message"]
    assert "Authentik did not answer" in msg and "unreachable" not in msg
    assert msg.endswith("; the user was not created")
    assert ak.fake.users == {}


def test_create_says_it_is_not_known_whether_an_unanswered_cleanup_removed_the_user(ak):
    lose = _lose_answer("DELETE", "/")

    def wrapper(request, handler):
        if request.url.path.endswith("/set_password/"):
            return httpx.Response(500)
        return lose(request, handler)
    _wrap_handler(ak, wrapper)
    r = ak.client.post("/api/admin/users", json={
        "username": "half", "email": "half@x.test", "password": "pw-long-enough"})
    assert r.status_code == 502, r.text
    assert "it is not known whether the half-created user 7 was removed" in r.json()["detail"]["message"]
    assert ak.fake.users == {}


@pytest.mark.parametrize("method, call", [
    ("PATCH", lambda ak, pk: ak.client.patch(f"/api/admin/users/{pk}", json={"name": "A"})),
    ("DELETE", lambda ak, pk: ak.client.delete(f"/api/admin/users/{pk}")),
])
@pytest.mark.parametrize("status, unknown", [(500, True), (504, True), (403, False)])
def test_a_5xx_on_a_write_may_have_been_applied_a_4xx_was_not(ak, method, call, status, unknown):
    pk = ak.fake.add_user("alice")

    def wrapper(request, handler):
        if request.method == method:
            if status >= 500:
                handler(request)            # applied, then a proxy answers
            return httpx.Response(status)
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = call(ak, pk)
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert f"HTTP {status}" in detail["message"]
    assert (_UNKNOWN in detail["message"]) is unknown
    assert detail.get("outcome_unknown", False) is unknown


@pytest.mark.parametrize("action, start", [("promote", []), ("demote", [ADMIN_PK])])
@pytest.mark.parametrize("status, unknown", [(502, True), (403, False)])
def test_a_5xx_on_a_role_change_may_have_been_applied_a_4xx_was_not(ak, action, start, status, unknown):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    ak.fake.add_user("other", [ADMIN_PK])
    pk = ak.fake.add_user("alice", start)
    ak.fake.fail[("POST", r"/api/v3/core/groups/.+_user/")] = status
    r = ak.client.post(f"/api/admin/users/{pk}/{action}")
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert f": {status}" in detail["message"]
    assert (_UNKNOWN in detail["message"]) is unknown
    assert detail.get("outcome_unknown", False) is unknown


@pytest.mark.parametrize("status", [403, 500])
def test_a_demote_that_fails_after_one_removal_says_it_may_be_partial(ak, status):
    for group in (ADMIN_PK, DEV_PK):
        ak.fake.groups[group]["is_superuser"] = True
    ak.fake.add_user("other", [ADMIN_PK])
    pk = ak.fake.add_user("alice", [ADMIN_PK, DEV_PK])
    removals = []

    def wrapper(request, handler):
        if request.url.path.endswith("/remove_user/"):
            removals.append(request.url.path)
            if len(removals) == 2:
                return httpx.Response(status)
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.post(f"/api/admin/users/{pk}/demote")
    assert r.status_code == 502, r.text
    detail = r.json()["detail"]
    assert detail["message"].endswith("; 1 group change(s) were made before it, so the change may be "
                                      "partial; reload the users to see how they are now")
    assert detail["outcome_unknown"] is True


@pytest.mark.parametrize("answer, unknown", [("timeout", True), (504, True), (403, False)])
def test_a_group_change_of_a_save_is_marked_when_it_may_have_been_made(ak, answer, unknown):
    if answer == 403:
        ak.fake.fail[("POST", r"/api/v3/core/groups/.+/add_user/")] = 403
    else:
        _wrap_handler(ak, _applied_then(answer))
    pk = ak.fake.add_user("alice")
    r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": ["User"]})
    assert r.json()["detail"]["outcome_unknown"] is unknown


def test_create_says_it_is_not_known_whether_a_cleanup_answered_5xx_removed_the_user(ak):
    def wrapper(request, handler):
        if request.url.path.endswith("/set_password/"):
            return httpx.Response(500)
        if request.method == "DELETE":
            handler(request)
            return httpx.Response(504)
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.post("/api/admin/users", json={
        "username": "half", "email": "half@x.test", "password": "pw-long-enough"})
    assert r.status_code == 502, r.text
    assert "it is not known whether the half-created user 7 was removed" in r.json()["detail"]["message"]
    assert ak.fake.users == {}


# ── answers that must not read as success, or as something else ──────────────

def test_a_write_refused_with_401_blames_the_token(ak):
    ak.fake.fail[("POST", r"/api/v3/core/users/")] = 401
    r = ak.client.post("/api/admin/users", json={
        "username": "eve", "email": "e@x.test", "password": "pw-long-enough"})
    assert r.status_code == 502, r.text
    assert "token" in r.json()["detail"]["message"].lower()


@pytest.mark.parametrize("body, errors", [
    ({"non_field_errors": ["Not like this."], "email": "Bad address.", "code": "invalid"},
     [([], "Not like this."), (["body", "email"], "Bad address.")]),
    ({"detail": "Not like this.", "name": ["", "Too long."]},
     [([], "Not like this."), (["body", "name"], "Too long.")]),
])
def test_authentiks_validation_errors_are_pinned_to_their_fields(ak, body, errors):
    def wrapper(request, handler):
        if request.method == "POST":
            return httpx.Response(400, json=body)
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.post("/api/admin/users", json={
        "username": "eve", "email": "e@x.test", "password": "pw-long-enough"})
    assert r.status_code == 400, r.text
    assert [(e["loc"], e["msg"]) for e in r.json()["detail"]["errors"]] == errors


def test_a_user_created_without_a_name_is_named_after_the_username(ak):
    r = ak.client.post("/api/admin/users", json={
        "username": "noname", "email": "n@x.test", "password": "pw-long-enough"})
    assert r.status_code == 200, r.text
    assert [u["name"] for u in ak.fake.users.values()] == ["noname"]


_NEW_USER = {"username": "new", "email": "n@x.test", "password": "pw-long-enough", "groups": ["User"]}
_EDIT = {"name": "A", "groups": ["User"]}


@pytest.mark.parametrize("method, path, body, groups, failure", [
    ("POST", "/api/admin/users", _NEW_USER, [], 500),
    ("POST", "/api/admin/users", _NEW_USER, [], httpx.ConnectError),
    ("PATCH", "/api/admin/users/{pk}", _EDIT, [], 500),
    ("PATCH", "/api/admin/users/{pk}", _EDIT, [], httpx.ConnectError),
    ("DELETE", "/api/admin/users/{pk}", None, [ADMIN_PK], 500),     # an admin: the guard reads them
    ("POST", "/api/admin/users/{pk}/promote", None, [], 500),
], ids=["create-500", "create-unreachable", "update-500", "update-unreachable", "delete", "promote"])
def test_a_group_list_that_cannot_be_read_stops_the_change(ak, method, path, body, groups, failure):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    ak.fake.add_user("other", [ADMIN_PK])
    pk = ak.fake.add_user("alice", groups)

    def wrapper(request, handler):
        if request.url.path == "/api/v3/core/groups/":
            if failure == 500:
                return httpx.Response(500)
            raise failure("refused")
        return handler(request)
    _wrap_handler(ak, wrapper)
    r = ak.client.request(method, path.format(pk=pk), json=body)
    assert r.status_code == 502, r.text
    assert ak.fake.writes() == []


def test_create_says_what_the_cleanup_answer_means(ak):
    """404 is as good as a delete that worked. After a 500 nobody knows whether the
    user is gone, which is not the same as a refusal."""
    cleanup = []

    def wrapper(request, handler):
        if request.url.path.endswith("/set_password/"):
            return httpx.Response(500)
        if request.method == "DELETE":
            return httpx.Response(cleanup[-1])
        return handler(request)
    _wrap_handler(ak, wrapper)
    said = {}
    for status in (204, 404, 403, 500):
        cleanup.append(status)
        r = ak.client.post("/api/admin/users", json={
            "username": f"half{status}", "email": "half@x.test", "password": "pw-long-enough"})
        said[status] = re.sub(r"\d+", "#", r.json()["detail"]["message"])    # without the user's id
    assert said[404] == said[204]
    assert len({said[204], said[403], said[500]}) == 3


def test_a_failed_admin_lookup_is_not_read_as_no_other_admin(ak):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    ak.fake.add_user("other", [ADMIN_PK])
    pk = ak.fake.add_user("alice", [ADMIN_PK])
    ak.fake.fail[("GET", rf"/api/v3/core/groups/{ADMIN_PK}/")] = 500
    r = ak.client.post(f"/api/admin/users/{pk}/demote")
    assert r.status_code == 502, r.text
    assert ak.fake.writes() == []


def test_delete_of_a_user_that_went_meanwhile_is_404(ak):
    pk = ak.fake.add_user("alice")
    ak.fake.fail[("DELETE", rf"/api/v3/core/users/{pk}/")] = 404
    r = ak.client.delete(f"/api/admin/users/{pk}")
    assert r.status_code == 404, r.text


def _reread_answers(response):
    """A wrapper: once a group change was made, reading the user answers ``response``."""
    changed = []

    def wrapper(request, handler):
        if request.url.path.endswith(("/add_user/", "/remove_user/")):
            changed.append(1)
        elif changed and re.fullmatch(r"/api/v3/core/users/\d+/", request.url.path):
            return response
        return handler(request)
    return wrapper


@pytest.mark.parametrize("call, answer", [
    ("promote", httpx.Response(404)),
    ("demote", httpx.Response(500)),
    ("promote", httpx.Response(200, text="<html>")),
    ("update", httpx.Response(404)),
], ids=["promote-404", "demote-500", "promote-not-json", "update-404"])
def test_a_change_whose_read_back_fails_still_says_it_was_made(ak, call, answer):
    ak.fake.groups[ADMIN_PK]["is_superuser"] = True
    ak.fake.add_user("other", [ADMIN_PK])
    pk = ak.fake.add_user("alice", [ADMIN_PK] if call == "demote" else [])
    _wrap_handler(ak, _reread_answers(answer))
    if call == "update":
        r = ak.client.patch(f"/api/admin/users/{pk}", json={"groups": ["User"]})
    else:
        r = ak.client.post(f"/api/admin/users/{pk}/{call}")
    assert r.status_code == 502, r.text
    assert "groups" in r.json()["detail"]["saved"]
