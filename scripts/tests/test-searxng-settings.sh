#!/usr/bin/env bash
# Checks configs/searxng/settings.yml.template: valid YAML, json format kept,
# CAPTCHA-prone engines disabled, longer back-off (issue #247).
set -u
# Needs PyYAML; set PYTHON to an interpreter that has it.
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
"${PYTHON:-python3}" -I - "$ROOT/configs/searxng/settings.yml.template" "$ROOT/scripts/tests/searxng-upstream-engines.txt" <<'PY'
import sys, yaml
d = yaml.safe_load(open(sys.argv[1]).read())
upstream = {l.strip() for l in open(sys.argv[2]) if l.strip() and not l.startswith("#")}
s = d["search"]
eng = {e["name"]: e for e in d["engines"]}
checks = [
    ("json format enabled", "json" in s["formats"]),
    ("brave/duckduckgo/startpage disabled",
     all(eng[n]["disabled"] is True for n in ("brave", "duckduckgo", "startpage"))),
    ("keyless engines enabled",
     all(eng[n]["disabled"] is False for n in ("bing", "mojeek", "wikipedia", "github", "stackoverflow", "askubuntu", "superuser"))),
    ("every engine name exists upstream (else it is dropped)", all(n in upstream for n in eng)),
    ("captcha back-off >= 1 day", s["suspended_times"]["SearxEngineCaptcha"] >= 86400),
    ("too-many-requests back-off >= 1 hour", s["suspended_times"]["SearxEngineTooManyRequests"] >= 3600),
]
bad = 0
for name, ok in checks:
    print(("ok   " if ok else "FAIL ") + name)
    bad += not ok
sys.exit(1 if bad else 0)
PY
