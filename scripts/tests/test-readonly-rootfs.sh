#!/bin/bash
# Real-image test of the services compose runs with a read-only root filesystem
# (#68). Each one is started from its own compose file, so what is tested is what
# gets deployed. The one override (ci_override) takes the host ports away: the
# runner may have something of its own on one. For every service:
#   - the container's root filesystem is read-only, and a write to it fails;
#   - it turns healthy and does its job (a write and a read back, a reload, ...);
#   - it comes back after a restart, when its tmpfs mounts are empty again;
#   - its log never mentions a read-only file system.
# The one-shot init containers must exit 0 and have done their work. A listed
# container without a check of its own job ("<container>: ...") fails the run.
#
# mcp-filesystem, mcp-fetch, mcp-browser and mcp-code-exec are read-only too and
# are tested by .github/workflows/mcp-code-exec.yml.
#
# CI only (.github/workflows/readonly-rootfs.yml). It creates /data and runs the
# stacks under their real container names, so it refuses to run anywhere but a
# fresh GitHub Actions runner.
#
# Usage: bash scripts/tests/test-readonly-rootfs.sh

set -uo pipefail

if [ "${GITHUB_ACTIONS:-}" != true ] || [ -e /data ]; then
    echo "refusing to run: for a throwaway GitHub Actions runner without /data only" >&2
    exit 2
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# "<compose file> <service> <container>".
# loadout-manager/tests/test_compose_readonly.py checks that these two lists name
# every read-only service of the compose files.
LONG_RUNNING=(
    "auth postgres authentik-postgres"
    "auth redis authentik-redis"
    "agentic dify-db dify-db"
    "agentic dify-redis dify-redis"
    "storage postgres postgres"
    "storage qdrant qdrant"
    "monitoring prometheus prometheus"
    "monitoring alertmanager alertmanager"
    "monitoring node-exporter node-exporter"
    "webui searxng searxng"
    "voice piper-openai piper-openai"
    "caddy caddy caddy"
)
ONE_SHOT=(
    "agentic dify-init-permissions dify-init-permissions"
    "agentic dify-plugin-db-init dify-plugin-db-init"
    "storage minio-init-permissions minio-init-permissions"
    "storage qdrant-init-permissions qdrant-init-permissions"
    "monitoring alertmanager-init-permissions alertmanager-init-permissions"
    "caddy caddy-init-permissions caddy-init-permissions"
)
# the compose files, in the order they are torn down
STACKS=(caddy voice webui monitoring storage agentic auth)

# Fake values: nothing here is a secret.
export AUTHENTIK_PG_PASSWORD=ci-only-authentik-pg
export AUTHENTIK_REDIS_PASSWORD=ci-only-authentik-redis
export DIFY_DB_PASSWORD=ci-only-dify-db
export DIFY_REDIS_PASSWORD=ci-only-dify-redis
export POSTGRES_ADMIN_PASSWORD=ci-only-postgres-admin
export MINIO_ROOT_PASSWORD=ci-only-minio-root
export ALERTMANAGER_WEBHOOK_TOKEN=ci-only-webhook-token
# only that the job is loaded is checked: MinIO itself is not started here
export MINIO_PROMETHEUS_TOKEN=ci-only-minio-metrics-token

PASS=0
FAIL=0
WORK=$(mktemp -d)

ok()   { echo "PASS  $*"; PASS=$((PASS + 1)); }
bad()  { echo "FAIL  $*"; FAIL=$((FAIL + 1)); }
# Containers that had a check of their own job: while IN_JOBS is 1, the name in
# front of the colon in check's label.
declare -A HAS_JOB_CHECK=()
IN_JOBS=0
# check "<what>" <command...>
check() {
    local what=$1
    shift
    [ "$IN_JOBS" = 0 ] || HAS_JOB_CHECK["${what%%:*}"]=1
    if "$@" > "$WORK/check.log" 2>&1; then
        ok "$what"
    else
        bad "$what"
        tail -20 "$WORK/check.log" | sed 's/^/      /'
    fi
}

dc() {   # <compose file> <args...>
    local file=$1
    shift
    docker compose -f "$REPO_ROOT/docker/compose.$file.yml" -f "$WORK/ci.$file.yml" "$@"
}

# No host ports: a runner can have a listener of its own on one (443 has been
# taken), and what is tested is the container, not Docker's port publishing. The
# requests below go to the container's own address instead. node-exporter runs in
# the host's network, so it has no `ports:` to take away: its listen port, and the
# healthcheck that asks it, move from 9100 to a free one.
ci_override() {   # <compose file>
    local file=$1 services service
    services=$(docker compose -f "$REPO_ROOT/docker/compose.$file.yml" config --services) || return 1
    echo "services:"
    for service in $services; do
        printf '  %s:\n    ports: !reset []\n' "$service"
        [ "$service" = node-exporter ] || continue
        docker compose -f "$REPO_ROOT/docker/compose.$file.yml" config --format json |
            jq -er --arg port "$NODE_EXPORTER_PORT" '
                # `config` may or may not have escaped a literal $ again
                def moved: gsub(":9100\\b"; ":" + $port) | gsub("\\$+"; "$$");
                .services["node-exporter"]
                | "    command: \(.command | map(moved) | tojson)",
                  "    healthcheck: \({test: (.healthcheck.test | map(moved))} | tojson)"' ||
            return 1
    done
}

cleanup() {
    local entry file service container
    if [ "$FAIL" -ne 0 ]; then
        for entry in "${LONG_RUNNING[@]}" "${ONE_SHOT[@]}"; do
            read -r file service container <<< "$entry"
            echo "--- $container log"
            docker logs "$container" 2>&1 | tail -40
        done
    fi
    docker rm -f piper > /dev/null 2>&1
    for file in "${STACKS[@]}"; do
        dc "$file" down -v > /dev/null 2>&1
    done
    rm -rf "$WORK"
}
trap cleanup EXIT

wait_healthy() {   # <container>
    local status
    for _ in $(seq 1 120); do
        status=$(docker inspect -f '{{.State.Health.Status}}' "$1" 2>/dev/null)
        [ "$status" = healthy ] && return 0
        sleep 2
    done
    echo "$1: still ${status:-without a status} after 240 s"
    return 1
}

wait_http() {   # <url>
    for _ in $(seq 1 60); do
        curl -sf -o /dev/null --max-time 10 "$1" && return 0
        sleep 2
    done
    echo "$1: no answer"
    return 1
}

# On the runner, without a published port. Looked up each time: a restart can
# give a container another address.
ip_of() {   # <container>
    docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$1" |
        awk '{ print $1 }'
}
url() {   # <container> <container port>
    echo "http://$(ip_of "$1"):$2"
}

# searxng has no compose healthcheck; every other long-running service does
wait_up() {   # <container>
    if [ "$1" = searxng ]; then
        wait_http "$(url searxng 8080)/healthz"
    else
        wait_healthy "$1"
    fi
}

read_only_root() {   # <container>
    [ "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$1")" = true ]
}

# everything the container can write to, for the CI log
writable() {   # <container>
    docker inspect -f '{{range .Mounts}}{{if .RW}}{{.Type}}:{{.Destination}} {{end}}{{end}}{{range $path, $opts := .HostConfig.Tmpfs}}tmpfs:{{$path}} {{end}}' "$1"
}

# as root, so that only the mount can refuse the write
root_write_fails() {   # <container>
    local out
    out=$(docker exec -u 0 "$1" sh -c 'touch /ro-probe' 2>&1) && return 1
    echo "$out"
    [[ "$out" == *"Read-only file system"* ]]
}

no_read_only_errors() {   # <container>
    local log
    log=$(docker logs "$1" 2>&1) || return 1
    # case-sensitive EROFS: node-exporter lists "erofs" among filesystem types
    if grep -E '[Rr]ead-only [Ff]ile ?[Ss]ystem|EROFS' <<< "$log"; then return 1; fi
}

# ── setup: what a host has before its first `up` ─────────────────────────────

docker network create ai-workstation > /dev/null || exit 1
docker network create --subnet 172.29.250.0/24 ai-loadout > /dev/null || exit 1
# compose.auth.yml creates ai-auth only for the Authentik server and worker, which
# are not started here; compose.caddy.yml needs it.
docker network create ai-auth > /dev/null || exit 1
sudo mkdir -p /data/authentik/postgres /data/authentik/redis /data/minio \
    /data/loadout-manager/alertmanager /data/caddy/certs /var/log/caddy || exit 1
sudo install -m 0644 "$REPO_ROOT/configs/caddy/Caddyfile.security" /data/caddy/Caddyfile || exit 1
# the two files init-secrets.sh renders from their templates
sed -e 's/@[A-Z0-9_]*@/ci-only-db-password/g' \
    "$REPO_ROOT/configs/postgres/init.sql.template" > "$REPO_ROOT/configs/postgres/init.sql" || exit 1
sed -e 's/@SEARXNG_SECRET_KEY@/ci-only-searxng-secret-0123456789abcdef/' \
    -e 's/@WORKSTATION_HOST@/localhost/' \
    "$REPO_ROOT/configs/searxng/settings.yml.template" > "$REPO_ROOT/configs/searxng/settings.yml" || exit 1
chmod 0644 "$REPO_ROOT/configs/postgres/init.sql" "$REPO_ROOT/configs/searxng/settings.yml"

# ── start ────────────────────────────────────────────────────────────────────

# for the CI log: what the runner itself listens on
docker compose version
sudo ss -Hltnp | sed 's/^/      /'

NODE_EXPORTER_PORT=$(python3 -c \
    'import socket; s = socket.socket(); s.bind(("", 0)); print(s.getsockname()[1])') || exit 1
for file in "${STACKS[@]}"; do
    ci_override "$file" > "$WORK/ci.$file.yml" || { bad "CI override for $file"; exit 1; }
done

start() {   # <compose file> <args...>
    dc "$@" || { bad "compose $*"; exit 1; }
}
# Qdrant's volume as an install from before the non-root Qdrant has it: root-owned
# and not empty. Docker gives an empty volume the ownership of the image's directory,
# which would hide an init container that does nothing.
start storage run --rm --no-deps --entrypoint touch qdrant-init-permissions \
    /qdrant-data/made-by-root
start auth up -d postgres redis
start agentic up -d dify-db dify-redis dify-init-permissions dify-plugin-db-init
start storage up -d postgres qdrant minio-init-permissions
start monitoring up -d prometheus alertmanager node-exporter
start webui up -d searxng
# Piper itself downloads a voice on its first start; the adapter's /health only
# needs the Wyoming port to accept a connection, so a listener stands in.
start voice up -d --no-deps piper-openai
docker run -d --name piper --network ai-workstation \
    "$(docker inspect -f '{{.Config.Image}}' piper-openai)" python -c \
    'import socket
s = socket.create_server(("0.0.0.0", 10200))
while True:
    s.accept()[0].close()' > /dev/null || { bad "piper stand-in"; exit 1; }
start caddy up -d caddy

for entry in "${LONG_RUNNING[@]}"; do
    read -r file service container <<< "$entry"
    echo "--- $container"
    echo "      writable: $(writable "$container")"
    check "$container: up" wait_up "$container"
    check "$container: root filesystem is read-only" read_only_root "$container"
    check "$container: a write to / fails" root_write_fails "$container"
done

# ── one-shot containers ──────────────────────────────────────────────────────

echo "--- one-shot containers"
for entry in "${ONE_SHOT[@]}"; do
    read -r file service container <<< "$entry"
    code=$(timeout 180 docker wait "$container")
    if [ "$code" = 0 ]; then ok "$container: exit 0"; else bad "$container: exit ${code:-none}"; fi
    check "$container: root filesystem is read-only" read_only_root "$container"
done

# from here to the restart section: what each container is there to do
IN_JOBS=1

owner_is() {   # <uid> <path...>
    local uid=$1 got
    shift
    got=$(sudo stat -c %u "$@" | sort -u)
    echo "owner: $got"
    [ "$got" = "$uid" ]
}
dify_volumes_owned() {
    local got
    got=$(docker run --rm --entrypoint stat \
        -v ai-agentic_dify-storage:/s -v ai-agentic_dify-plugin-storage:/p \
        "$(docker inspect -f '{{.Config.Image}}' dify-init-permissions)" -c %u /s /p | sort -u)
    echo "owner: $got"
    [ "$got" = 1001 ]
}
qdrant_volume_owned() {
    local got
    # its own message: it found something that was not qdrant's and changed it
    docker logs qdrant-init-permissions 2>&1 | grep -F 'chown -R 1000:1000 /qdrant-data' || return 1
    got=$(docker run --rm --entrypoint stat -v ai-storage_qdrant-data:/q \
        "$(docker inspect -f '{{.Config.Image}}' qdrant-init-permissions)" \
        -c %u /q /q/made-by-root | sort -u)
    echo "owner: $got"
    [ "$got" = 1000 ]
}
plugin_db_exists() {
    [ "$(docker exec dify-db psql -U dify -d dify -Atc \
        "select 1 from pg_database where datname='dify_plugin'")" = 1 ]
}
check "dify-init-permissions: volumes belong to 1001" dify_volumes_owned
check "dify-plugin-db-init: database dify_plugin exists" plugin_db_exists
check "minio-init-permissions: /data/minio belongs to 10900" owner_is 10900 /data/minio
check "qdrant-init-permissions: took over the root-owned volume" qdrant_volume_owned
check "caddy-init-permissions: state belongs to 10080" owner_is 10080 /data/caddy/certs /var/log/caddy
check "alertmanager-init-permissions: live config written" \
    sudo test -s /data/loadout-manager/alertmanager/alertmanager.yml

# ── each service does its job ────────────────────────────────────────────────

pg_write() {   # <container> <user> <db>
    docker exec "$1" psql -U "$2" -d "$3" -v ON_ERROR_STOP=1 \
        -c 'create table ro_proof(x int)' -c 'insert into ro_proof values (41)'
}
pg_read() {   # <container> <user> <db>
    [ "$(docker exec "$1" psql -U "$2" -d "$3" -Atc 'select x from ro_proof')" = 41 ]
}
# what backup.sh runs
pg_dump_all() {   # <container> <user>
    docker exec "$1" pg_dumpall -U "$2" > "$WORK/$1.sql" && grep -q ro_proof "$WORK/$1.sql"
}
PG=("authentik-postgres authentik authentik" "dify-db dify dify" "postgres admin postgres")
for entry in "${PG[@]}"; do
    read -r container user db <<< "$entry"
    check "$container: write" pg_write "$container" "$user" "$db"
    check "$container: read back" pg_read "$container" "$user" "$db"
    check "$container: pg_dumpall" pg_dump_all "$container" "$user"
done
init_sql_ran() {
    [ "$(docker exec postgres psql -U admin -d postgres -Atc \
        "select count(*) from pg_database where datname in ('langfuse','n8n','dify')")" = 3 ]
}
check "postgres: init.sql ran on the first start" init_sql_ran

redis_write() {   # <container>
    [ "$(docker exec "$1" redis-cli set ro-proof 41)" = OK ]
}
redis_read() {   # <container>
    [ "$(docker exec "$1" redis-cli get ro-proof)" = 41 ]
}
redis_bgsave() {   # <container>
    local info
    docker exec "$1" redis-cli bgsave || return 1
    for _ in $(seq 1 30); do
        info=$(docker exec "$1" redis-cli info persistence)
        [[ "$info" == *rdb_bgsave_in_progress:0* ]] && break
        sleep 1
    done
    [[ "$info" == *rdb_last_bgsave_status:ok* ]] && docker exec "$1" test -s /data/dump.rdb
}
for container in authentik-redis dify-redis; do
    check "$container: write" redis_write "$container"
    check "$container: read back" redis_read "$container"
    check "$container: snapshot to /data" redis_bgsave "$container"
done

addresses() {   # call again after a restart
    QD=$(url qdrant 6333)
    PROM=$(url prometheus 9090)
    AM=$(url alertmanager 9093)
}
addresses
qd() { curl -sf --max-time 60 "$@"; }
qdrant_write() {
    qd -X PUT "$QD/collections/ro" -H 'Content-Type: application/json' \
        -d '{"vectors":{"size":4,"distance":"Dot"}}' || return 1
    qd -X PUT "$QD/collections/ro/points?wait=true" -H 'Content-Type: application/json' \
        -d '{"points":[{"id":1,"vector":[1,0,0,0]}]}'
}
qdrant_count() {   # <collection>
    qd -X POST "$QD/collections/$1/points/count" -H 'Content-Type: application/json' \
        -d '{"exact":true}' | jq -e '.result.count == 1'
}
# create a snapshot, download it, restore it by upload into a second collection
qdrant_snapshots() {
    local name
    name=$(qd -X POST "$QD/collections/ro/snapshots?wait=true" | jq -er .result.name) || return 1
    qd -o "$WORK/ro.snapshot" "$QD/collections/ro/snapshots/$name" || return 1
    qd -X POST "$QD/collections/ro_restored/snapshots/upload?wait=true&priority=snapshot" \
        -F "snapshot=@$WORK/ro.snapshot" || return 1
    qdrant_count ro_restored || return 1
    qd -X POST "$QD/snapshots?wait=true" | jq -e .result.name || return 1
    docker exec qdrant test -s "/qdrant/storage/snapshots/ro/$name"
}
check "qdrant: write" qdrant_write
check "qdrant: read back" qdrant_count ro
check "qdrant: snapshot, download, upload and full snapshot" qdrant_snapshots

prom_scrapes() {
    for _ in $(seq 1 30); do
        curl -sf "$PROM/api/v1/query?query=up%7Bjob%3D%22prometheus%22%7D" \
            | jq -e '.data.result[0].value[1] == "1"' && return 0
        sleep 2
    done
    return 1
}
prom_reload() {
    local metrics
    docker exec prometheus promtool check config /etc/prometheus/prometheus.yml || return 1
    docker kill -s HUP prometheus || return 1
    sleep 3
    metrics=$(curl -sf "$PROM/metrics") || return 1
    grep -q '^prometheus_config_last_reload_successful 1' <<< "$metrics"
}
check "prometheus: scrapes and answers a query" prom_scrapes
check "prometheus: config check and SIGHUP reload" prom_reload
prom_up() {   # <job>
    for _ in $(seq 1 45); do
        curl -sf "$PROM/api/v1/query?query=up%7Bjob%3D%22$1%22%7D" \
            | jq -e '.data.result[0].value[1] == "1"' && return 0
        sleep 2
    done
    return 1
}
prom_minio_job() {
    curl -sf "$PROM/api/v1/targets" \
        | jq -e 'any(.data.activeTargets[]; .labels.job == "minio")'
}
check "prometheus: scrapes qdrant" prom_up qdrant
check "prometheus: MinIO job loaded when a token is set" prom_minio_job

am_alert() {
    curl -sf -X POST "$AM/api/v2/alerts" -H 'Content-Type: application/json' \
        -d '[{"labels":{"alertname":"RoProof","severity":"warning"}}]' || return 1
    curl -sf "$AM/api/v2/alerts" | jq -e 'any(.[]; .labels.alertname == "RoProof")'
}
am_reload() {
    docker exec alertmanager test -s /tmp/webhook-token && curl -sf -X POST "$AM/-/reload"
}
check "alertmanager: takes an alert" am_alert
check "alertmanager: webhook token written, config reloads" am_reload

node_metrics() {
    local metrics
    metrics=$(curl -sf "http://127.0.0.1:$NODE_EXPORTER_PORT/metrics") || return 1
    grep -q '^node_filesystem_avail_bytes{.*mountpoint="/"' <<< "$metrics"
}
check "node-exporter: reports the host's filesystems" node_metrics

searxng_search() {
    curl -sf --max-time 60 "$(url searxng 8080)/search?q=kovati&format=json" | jq -e '.query == "kovati"'
}
check "searxng: answers a JSON search" searxng_search
# declared by the image, so writable without a line in the compose file
searxng_cache_is_volume() {
    docker inspect -f '{{range .Mounts}}{{println .Type .Destination}}{{end}}' searxng \
        | grep -x 'volume /var/cache/searxng'
}
check "searxng: /var/cache/searxng is a volume" searxng_cache_is_volume

check "piper-openai: /health reaches the Wyoming port" wait_http "$(url piper-openai 8000)/health"

# the real Caddyfile: `tls internal` issues certificates and the site logs
caddy_serves() {
    local code
    for _ in $(seq 1 30); do
        code=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 10 \
            --resolve "ai.local:443:$(ip_of caddy)" https://ai.local/)
        [ "$code" = 302 ] && break
        sleep 2
    done
    echo "status $code"
    [ "$code" = 302 ] && sudo test -s /var/log/caddy/access.log \
        && sudo find /data/caddy/certs -name '*.crt' | grep . > /dev/null
}
# as deploy-phase13.sh and the runbooks do
caddy_reload() {
    docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
}
check "caddy: TLS, redirect, certificates and access log" caddy_serves
check "caddy: reload" caddy_reload
check "caddy: Prometheus scrapes its metrics" prom_up caddy
# for the CI log: the trust store step Caddy cannot complete as non-root
docker logs caddy 2>&1 | grep 'install root certificate' | tail -1 | sed 's/^/      /'

IN_JOBS=0
for entry in "${LONG_RUNNING[@]}" "${ONE_SHOT[@]}"; do
    read -r file service container <<< "$entry"
    check "$container: has a check of its own job" test -n "${HAS_JOB_CHECK[$container]:-}"
done

# ── restart: the tmpfs mounts start empty again ──────────────────────────────

echo "--- restart"
for entry in "${LONG_RUNNING[@]}"; do
    read -r file service container <<< "$entry"
    check "$container: restart" docker restart "$container"
done
for entry in "${LONG_RUNNING[@]}"; do
    read -r file service container <<< "$entry"
    check "$container: up again" wait_up "$container"
done
addresses
for entry in "${PG[@]}"; do
    read -r container user db <<< "$entry"
    check "$container: data still there" pg_read "$container" "$user" "$db"
done
for container in authentik-redis dify-redis; do
    check "$container: data still there" redis_read "$container"
done
check "qdrant: data still there" qdrant_count ro
check "alertmanager: webhook token written again, config reloads" am_reload

echo "--- logs"
for entry in "${LONG_RUNNING[@]}" "${ONE_SHOT[@]}"; do
    read -r file service container <<< "$entry"
    check "$container: no read-only file system errors in its log" no_read_only_errors "$container"
done

echo ""
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
