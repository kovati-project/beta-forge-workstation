"""Stand-in for psql on Authentik's database, for the owner check of lib/first-owner.sh.

The docker stubs of test-healthcheck.sh and test-predeploy-env-keys.sh pass it the
arguments of their `docker exec`. It runs the query in SQLite, which may only read, on
tables laid out as a release has them (STUB_AK_LAYOUT) holding one situation
(STUB_AK_CASE). Whatever a query returns is also added to the file in STUB_AK_ANSWERS.

Layouts, named after the last release that has them:
  2025.12  passwords on the user, group members in authentik_core_user_ak_groups; the
           unused table authentik_core_user_groups is there too
  2026.2   group members in authentik_core_user_groups
  2026.8   as 2026.2, with /setup (migration 0058_setup)
  2026.11  passwords in password devices; the old column stays, empty
  moving   an upgrade to 2026.11 that has made the device table but not filled it
"""

import os
import sqlite3
import sys

# What every password in here holds, so that a test can see one come out.
HASH = "pbkdf2_sha256$1000000$HASHMARK"
NONE = "!unusableHASHMARK"  # Django's mark for "no password"


def user(name, pw=NONE, kind="internal", active=True, login=None, admin=False):
    return (name, pw, kind, active, login, admin)


AKADMIN_NEW = user("akadmin", admin=True)
AKADMIN_SET = user("akadmin", HASH, login="2026-01-02", admin=True)
# Accounts of Authentik itself, there with or without an owner.
OWN = [user("AnonymousUser", ""), user("ak-outpost-1", "", "internal_service_account")]

CASES = {
    "owned": [AKADMIN_SET],
    "owned-never-signed-in": [user("akadmin", HASH, admin=True)],
    "open": [AKADMIN_NEW],
    "open-empty": [user("akadmin", "", admin=True)],
    "open-old-admin": [AKADMIN_NEW, user("old", HASH, active=False, admin=True)],
    # another owner
    "akadmin-unused": [AKADMIN_NEW, user("kim", HASH, admin=True)],
    "akadmin-off": [user("akadmin", active=False, admin=True), user("kim", HASH, admin=True)],
    "akadmin-gone": [user("kim", HASH, admin=True)],
    # cannot be told
    "nobody": [],
    "akadmin-off-alone": [user("akadmin", active=False, admin=True)],
    "akadmin-signed-in": [user("akadmin", login="2026-01-02", admin=True)],
    "member": [AKADMIN_NEW, user("kim", HASH)],
    "other-signs-in-elsewhere": [AKADMIN_NEW, user("kim", admin=True)],
    "external": [AKADMIN_NEW, user("kim", "", "external")],
    "service-password": [AKADMIN_NEW, user("robot", HASH, "service_account")],
}


def build(layout, case):
    members = (
        "authentik_core_user_ak_groups" if layout == "2025.12" else "authentik_core_user_groups"
    )
    devices = layout in ("2026.11", "moving")
    migrations = [("authentik_core", "0001_initial")]
    if layout in ("2026.8", "2026.11", "moving"):
        migrations.append(("authentik_core", "0058_setup"))
    if layout == "2026.11":
        migrations.append(("authentik_stages_password", "0011_password_devices"))

    db = sqlite3.connect(":memory:")
    db.executescript(f"""
        CREATE TABLE django_migrations (app TEXT, name TEXT);
        CREATE TABLE authentik_core_user (id INTEGER, username TEXT UNIQUE, password TEXT,
            type TEXT, is_active BOOLEAN, last_login TEXT);
        CREATE TABLE authentik_core_group (group_uuid TEXT, is_superuser BOOLEAN);
        CREATE TABLE {members} (user_id INTEGER, group_id TEXT);
        INSERT INTO authentik_core_group VALUES ('admins', 1), ('others', 0);
    """)
    if layout == "2025.12":  # Django's own, never filled
        db.execute("CREATE TABLE authentik_core_user_groups (user_id INTEGER, group_id INTEGER)")
    if devices:
        db.execute(
            "CREATE TABLE authentik_stages_password_passworddevice"
            " (user_id INTEGER UNIQUE, password TEXT NOT NULL)"
        )
    db.executemany("INSERT INTO django_migrations VALUES (?, ?)", migrations)
    people = CASES[case] + (OWN if case != "nobody" else [])
    for uid, (name, pw, kind, active, login, admin) in enumerate(people, 1):
        # With devices, only a password that can be used has a row, and the column is empty.
        column = None if layout == "2026.11" else pw
        db.execute(
            "INSERT INTO authentik_core_user VALUES (?, ?, ?, ?, ?, ?)",
            (uid, name, column, kind, active, login),
        )
        if layout == "2026.11" and pw and not pw.startswith("!"):
            db.execute("INSERT INTO authentik_stages_password_passworddevice VALUES (?, ?)",
                       (uid, pw))
        db.execute(f"INSERT INTO {members} VALUES (?, ?)", (uid, "admins" if admin else "others"))
    db.commit()
    return db


def may_only_read(action, *_):
    reads = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION)
    return sqlite3.SQLITE_OK if action in reads else sqlite3.SQLITE_DENY


def main(argv):
    as_the_scripts_call_it = ["exec", "-e", "PGOPTIONS=-c statement_timeout=5000"] + (
        "authentik-postgres psql -X -w -U authentik -d authentik -Atqc".split()
    )
    if argv[:-1] != as_the_scripts_call_it:
        print(f"stub psql: unhandled: {argv[:-1]}", file=sys.stderr)
        return 99
    db = build(os.environ.get("STUB_AK_LAYOUT", "2025.12"), os.environ.get("STUB_AK_CASE", "owned"))
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    db.create_function("to_regclass", 1, lambda name: name if name in tables else None)
    db.set_authorizer(may_only_read)
    rows = db.execute(argv[-1]).fetchall()
    answer = "".join("|".join("" if v is None else str(v) for v in row) + "\n" for row in rows)
    if os.environ.get("STUB_AK_ANSWERS"):
        with open(os.environ["STUB_AK_ANSWERS"], "a") as log:
            log.write(answer)
    sys.stdout.write(answer)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
