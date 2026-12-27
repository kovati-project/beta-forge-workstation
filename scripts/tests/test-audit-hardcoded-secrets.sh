#!/usr/bin/env bash
# security-hardening-audit.sh looks for hardcoded secrets in compose and config files,
# not in docker/.env, its backups or the rendered configs, and never prints a value.
#
# The audit runs in a throwaway tree against stub `docker`, `curl` and `sudo`.
# Every value is fake. Nothing touches Docker, the network or the firewall.
#
# Usage: bash scripts/tests/test-audit-hardcoded-secrets.sh   (exit 0 = all passed)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASSES=0
FAILS=0
pass() { PASSES=$((PASSES + 1)); echo "  ok   $1"; }
fail() { FAILS=$((FAILS + 1)); echo "  FAIL $1"; }
check() { # check <description> <command...>
    local desc=$1
    shift
    if "$@"; then pass "$desc"; else fail "$desc"; fi
}
says()  { grep -qF -- "$1" <<<"$OUT"; }
lacks() { ! grep -qF -- "$1" <<<"$OUT"; }

REPO="$WORK/repo"
STUB="$WORK/bin"
FAKE=Zq9fakevalue   # part of every fake secret below; must never be printed
CLEAN_LINE='✓ No obvious hardcoded secrets in compose and config files'
mkdir -p "$STUB"
for c in docker curl sudo; do printf '#!/usr/bin/env bash\nexit 1\n' > "$STUB/$c"; done
chmod +x "$STUB"/*

reset() {
    rm -rf "$REPO"
    mkdir -p "$REPO/scripts/lib" "$REPO/docker" "$REPO/configs/authentik" "$REPO/configs/systemd" \
        "$REPO/configs/postgres" "$REPO/configs/searxng"
    cp "$ROOT/scripts/security-hardening-audit.sh" "$REPO/scripts/"
    cp "$ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
}
put() { printf '%s\n' "$2" > "$REPO/$1"; } # put <file> <content>
run() {
    OUT=$(PATH="$STUB:$PATH" timeout 60 bash "$REPO/scripts/security-hardening-audit.sh" 2>&1 </dev/null)
}
found() { # found <count> <file:line name>
    says "✗ $1 potential hardcoded secrets found" && says "    $2"
}

echo "the secret files of a real install"
reset
for f in docker/.env docker/.env.local docker/.env.bak-20260101-000000 \
         docker/.env.bak-write-abc123 docker/.env.bak-new-abc123 docker/.env.bak-n8n-abc123 \
         docker/.env.bak-kept-abc123 docker/postgres-roles.bak-20260101-db-abc.sql \
         configs/authentik/.env configs/postgres/init.sql configs/postgres/.init.sql.abc123 \
         configs/searxng/settings.yml configs/searxng/settings.yml.tmp.abc123; do
    put "$f" "POSTGRES_PASSWORD=$FAKE
secret_key: \"$FAKE\""
done
run
check "pass"                                    says "$CLEAN_LINE"
check "no value printed"                        lacks "$FAKE"

echo "the tracked docker/ and configs/ of this repository"
reset
while IFS= read -r -d '' f; do
    mkdir -p "$REPO/$(dirname "$f")"
    cp "$ROOT/$f" "$REPO/$f"
done < <(git -C "$ROOT" ls-files -z docker configs)
check "were copied"                             test -f "$REPO/docker/compose.webui.yml"
run
check "pass"                                    says "$CLEAN_LINE"

echo "references, placeholders and empty values"
reset
put docker/compose.a.yml "      - POSTGRES_PASSWORD=\${PG_PASSWORD}
      - API_KEY=\$API_KEY
      - ADMIN_PASSWORD=\${ADMIN_PASSWORD:-}
      - MCP_AUTH_TOKEN=\${FETCH_TOKEN:-\${MCP_AUTH_TOKEN}}
      - LLM_API_KEY=\${LLM_PROXY_API_KEY:-local-llm}
      - SECRET_KEY=\${SECRET_KEY:?set it in docker/.env}
      - OPENAI_API_KEYS=EMPTY;EMPTY
      - MAX_INPUT_TOKENS=229376
      - SECRET_KEY_FILE=secret_key
      - LANGFUSE_SALT=\${LANGFUSE_SALT}
      - REDISCLI_AUTH=\${REDIS_PASSWORD:-}
      - INNER_API_KEY_FOR_PLUGIN=\${DIFY_INNER_API_KEY}
      - API_KEY_HEADER=Authorization
      - \"\${OIDC_CLIENT_SECRET:+CLIENT_SECRET=}\${OIDC_CLIENT_SECRET:-ENABLE_COMMUNITY_SHARING=unset-CLIENT_SECRET}\"
      api_keys: []
      if [ \"\$\$JUPYTER_TOKEN\" = changeme ]; then"
put configs/c.yml "secret_key: \"@SEARXNG_SECRET_KEY@\"
apiKey: \${{ secrets.LLM_API_KEY }}
  # Each id is a bearer secret: whoever has the URL can call it
      credentials_file: /run/x
      secret: {}"
put configs/d.json '{"apiKey": "REPLACE-WITH-A-KEY", "password": ""}'
put docker/.env.example "GF_ADMIN_PASSWORD=
# API_KEY=<the key>"
run
check "pass"                                    says "$CLEAN_LINE"

one() { # one <description> <file> <content> <name in the finding>
    reset
    put docker/.env "POSTGRES_PASSWORD=$FAKE"
    put "$2" "$3"
    run
    check "$1: fails"                           found 1 "$2:1 $4"
    check "$1: no value printed"                lacks "$FAKE"
}
echo "a hardcoded secret"
one "compose list entry"     docker/compose.a.yml "      - POSTGRES_PASSWORD=$FAKE" POSTGRES_PASSWORD
one "compose mapping"        docker/compose.a.yml "      MINIO_ROOT_PASSWORD: \"$FAKE\"" MINIO_ROOT_PASSWORD
one "literal default"        docker/compose.a.yml "      - DB_PASSWORD=\${DB_PASSWORD:-$FAKE}" DB_PASSWORD
one "default of another name" docker/compose.a.yml "      - API_KEY=\${OTHER:-$FAKE}" API_KEY
one "default in a command"   docker/compose.a.yml "      command: run --x \${REDIS_PASSWORD:-$FAKE}" REDIS_PASSWORD
one "default that sets a name" docker/compose.a.yml "      - \"\${OIDC_SECRET:+A=}\${OIDC_SECRET:-SOME_NAME=$FAKE}\"" OIDC_SECRET
one "value after the SSO name" docker/compose.a.yml "      - \"\${OIDC_SECRET:+A=}\${OIDC_SECRET:-ENABLE_COMMUNITY_SHARING=$FAKE}\"" OIDC_SECRET
one "commented out"          docker/compose.a.yml "      # - API_KEY=$FAKE" API_KEY
one "config yaml"            configs/c.yml "  smtp_auth_password: '$FAKE'" smtp_auth_password
one "config json"            configs/d.json "{\"apiKey\": \"$FAKE\"}" apiKey
one "env example"            docker/.env.example "HF_TOKEN=$FAKE" HF_TOKEN
one "CRLF file"              configs/c.ini "secret_key = $FAKE"$'\r' secret_key
one "salt"                   docker/compose.a.yml "      - SALT=\${LANGFUSE_SALT:-$FAKE}" SALT
one "prefixed salt"          docker/compose.a.yml "      - LANGFUSE_SALT=$FAKE" LANGFUSE_SALT
one "redis-cli auth"         docker/compose.a.yml "      - REDISCLI_AUTH=$FAKE" REDISCLI_AUTH
one "server key default"     docker/compose.a.yml "      - SERVER_KEY=\${DIFY_PLUGIN_DAEMON_KEY:-$FAKE}" SERVER_KEY
one "plugin daemon key"      docker/compose.a.yml "      - PLUGIN_DAEMON_KEY=$FAKE" PLUGIN_DAEMON_KEY
one "api_key inside a name"  docker/compose.a.yml "      - INNER_API_KEY_FOR_PLUGIN=$FAKE" INNER_API_KEY_FOR_PLUGIN
one "_PASS"                  docker/compose.a.yml "      - SMTP_PASS=$FAKE" SMTP_PASS
one "_PWD"                   docker/compose.a.yml "      - DB_PWD=$FAKE" DB_PWD
one "encryption key"         docker/compose.a.yml "      - N8N_ENCRYPTION_KEY=$FAKE" N8N_ENCRYPTION_KEY
one "AWS secret access key"  docker/compose.a.yml "      - AWS_SECRET_ACCESS_KEY=$FAKE" AWS_SECRET_ACCESS_KEY
one "inline credentials"     configs/c.yml "    credentials: $FAKE" credentials
one "flow list"              configs/c.yml "api_keys: [\"$FAKE\"]" api_keys
one "systemd template"       configs/systemd/ai-workstation.service.in "Environment=API_KEY=$FAKE" API_KEY
one "quoted systemd"         configs/systemd/ai-workstation.service.in "Environment=\"API_KEY=$FAKE\"" API_KEY
one "commented yaml key"     configs/c.yml "  # password: $FAKE" password

echo "part of a value is not a name"
reset
put configs/c.yml "url: http://h/$FAKE-token:1
dsn: redis://$FAKE-secret:pw@h
query: http://h/x?$FAKE-token=1
opt: FOO=$FAKE-token=1"
run
check "is not reported"                         says "$CLEAN_LINE"
check "and not printed"                         lacks "$FAKE"

reset
put docker/compose.a.yml "      - GF_PASSWORD=changeme"
put configs/c.yml "token: $FAKE"
run
check "two findings are both listed"            found 2 "docker/compose.a.yml:1 GF_PASSWORD"
check "...the second too"                       says "    configs/c.yml:1 token"
check "...and no value"                         lacks "$FAKE"

if [[ $EUID -ne 0 ]]; then
    echo "a file that cannot be read"
    reset
    put configs/c.yml "a: b"
    chmod 000 "$REPO/configs/c.yml"
    run
    check "is not reported as clean"            says '✗ Hardcoded secrets not checked'
    check "...and the audit reaches its summary" says 'Automated checks:'
    reset
    mkdir "$REPO/configs/locked"
    chmod 000 "$REPO/configs/locked"
    run
    check "nor is a directory that cannot be read" says '✗ Hardcoded secrets not checked'
    chmod 700 "$REPO/configs/locked"
fi

echo
echo "$PASSES passed, $FAILS failed"
[[ "$FAILS" -eq 0 ]]
