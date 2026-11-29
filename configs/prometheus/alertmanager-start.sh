#!/bin/sh
# Alertmanager launcher (compose.monitoring.yml entrypoint, busybox sh).
#
# Alertmanager cannot read environment variables from its config and cannot
# conditionally include a receiver, so this renders the config before starting:
#
#   ALERTMANAGER_EXTERNAL_WEBHOOK_URL set (http/https)  the URL is written to a
#       0600 file that `url_file:` points at, and the config is used as-is.
#   unset, empty or not http(s)://                      the blocks between
#       "# >>> external-receiver" and "# <<< external-receiver" are deleted, so
#       nothing but the in-app (log-only) receivers remains.
#
# Everything after the script name is passed to alertmanager as flags. The URL
# is never printed: for ntfy the topic name is the only access control.
# Overridable for tests: AM_BIN, AM_CONFIG_SRC, AM_CONFIG_OUT, AM_URL_FILE.
set -eu

BIN=${AM_BIN:-/bin/alertmanager}
SRC=${AM_CONFIG_SRC:-/etc/alertmanager/alertmanager.yml}
OUT=${AM_CONFIG_OUT:-/tmp/alertmanager.yml}
URL_FILE=${AM_URL_FILE:-/tmp/external-webhook-url}

umask 077

url=$(printf '%s' "${ALERTMANAGER_EXTERNAL_WEBHOOK_URL:-}" | tr -d '[:space:]')
case "$url" in
  http://?*|https://?*)
    printf '%s' "$url" > "$URL_FILE"
    cp "$SRC" "$OUT"
    echo "alertmanager-start: external webhook receiver enabled" >&2
    ;;
  "")
    rm -f "$URL_FILE"
    sed '/# >>> external-receiver/,/# <<< external-receiver/d' "$SRC" > "$OUT"
    echo "alertmanager-start: ALERTMANAGER_EXTERNAL_WEBHOOK_URL unset, log-only" >&2
    ;;
  *)
    rm -f "$URL_FILE"
    sed '/# >>> external-receiver/,/# <<< external-receiver/d' "$SRC" > "$OUT"
    echo "alertmanager-start: WARNING ALERTMANAGER_EXTERNAL_WEBHOOK_URL is not an http(s):// URL, ignored, log-only" >&2
    ;;
esac

exec "$BIN" --config.file="$OUT" "$@"
