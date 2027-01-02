#!/usr/bin/env bash
# reset-secrets.sh must delete nothing when a run is cut short before the deletion, or
# when Docker can't be reached: Ctrl-C, SIGTERM and SIGHUP at several moments, a Docker
# that is missing, refuses, hangs or goes away, containers left running, a docker/.env
# that Compose can't read, that is a link or that can't be copied.
# (Its other behaviour is covered in test-script-defects.sh.)
#
# Runs a copy of the real script inside a temporary repo, on a terminal of its own (so
# Ctrl-C reaches the whole foreground process group, as typed), against a stub `docker`
# and stubs around `cp`, `mv`, `rm` and `date`. Nothing touches a Docker daemon.
# What it can NOT prove: what the real Compose does on Ctrl-C (the stub exits 130).
#
# Usage: bash scripts/tests/test-reset-secrets-abort.sh      (exit 0 = all passed)

# The checks given to `eval` are single-quoted on purpose.
# shellcheck disable=SC2016

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_ROOT="$(cd "$HERE/../.." && pwd)"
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

REPO="$WORK/repo"
mkdir -p "$REPO/scripts/lib" "$REPO/docker"
cp "$REAL_ROOT/scripts/reset-secrets.sh" "$REPO/scripts/"
cp "$REAL_ROOT"/scripts/lib/*.sh "$REPO/scripts/lib/"
cp "$REAL_ROOT"/docker/compose.*.yml "$REPO/docker/"
stack_files=("$REPO"/docker/compose.*.yml)
STACKS=${#stack_files[@]}

# ── stubs ─────────────────────────────────────────────────────────────────────
# Knobs (env):
#   STUB_AT="<moment> ..."  pause there (the marker file says so) for the signal:
#                        down:<n> | ps | cp | mv | moved | rm:<file> | volume
#   STUB_INT_RC=<rc>     how a paused `down` ends on Ctrl-C (default 130, as Compose)
#   STUB_PS=fail|hang    `docker ps` is refused / never answers
#   STUB_DOWN_RC=<rc>    `down` number STUB_DOWN_FROM (default 1) and later exit <rc>
#   STUB_DOWN_ONLY=1     ... only that one
#   STUB_PS_AFTER=fail   `docker ps` fails once a `down` has run
#   STUB_LEFT="<name>|<working dir>|<config files>"  still running after the stops
#   STUB_DOWN_SLEEP=<s>  the second `down` takes <s> seconds
#   STUB_VOLUMES=hang    `docker volume ls` never answers
#   STUB_CP=full|short   the copy stops half way: with an error / with exit 0
#   STUB_CP=gone         docker/.env is gone once it is copied
# `down` also fails, as Compose does, while docker/.env has a quote that never closes.
#   STUB_MV=fail         renaming fails
#   STUB_RM_FAIL=<file>  <file> can't be deleted
STUB="$WORK/bin"
mkdir -p "$STUB"
# at <moment>: is it one of STUB_AT? pause: say that the moment is here and wait for
# the signal. If none ends the process, it goes on after 3 s.
cat > "$STUB/pause" <<'EOF'
: > "$STUB_MARK"
/usr/bin/sleep 3
: > "$STUB_MARK.done"      # not reached when the signal ends the stub
EOF
cat > "$STUB/docker" <<'EOF'
#!/usr/bin/env bash
at() { [[ " ${STUB_AT:-} " == *" $1 "* ]]; }
echo "docker $*" >> "$STUB_LOG"
case "$1" in
  ps)
    at ps && . "$STUB_DIR/pause"
    [ "${STUB_PS:-}" = hang ] && exec /usr/bin/sleep 20
    if [ "${STUB_PS:-}" = fail ] || { [ "${STUB_PS_AFTER:-}" = fail ] && grep -q ' down$' "$STUB_LOG"; }; then
        echo "stub: permission denied while trying to connect to the Docker daemon socket" >&2
        exit 1
    fi
    case "$*" in *working_dir*) [ -z "${STUB_LEFT:-}" ] || echo "$STUB_LEFT" ;; esac ;;
  compose)
    n=$(grep -c ' down$' "$STUB_LOG")
    if at "down:$n"; then
        trap 'exit ${STUB_INT_RC:-130}' INT TERM      # it handles the signal
        . "$STUB_DIR/pause"
    fi
    [ "$n" = 2 ] && [ -n "${STUB_DOWN_SLEEP:-}" ] && exec /usr/bin/sleep "$STUB_DOWN_SLEEP"
    if [ -f docker/.env ] && grep -q '^BROKEN="[^"]*$' docker/.env; then
        echo "failed to read $PWD/docker/.env: line 3: unterminated quoted value" >&2
        exit 1
    fi
    from=${STUB_DOWN_FROM:-1}
    if [ -n "${STUB_DOWN_RC:-}" ] && [ "$n" -ge "$from" ]; then
        if [ -z "${STUB_DOWN_ONLY:-}" ] || [ "$n" = "$from" ]; then
            echo "stub: compose down failed" >&2
            exit "$STUB_DOWN_RC"
        fi
    fi ;;
  volume)
    at volume && . "$STUB_DIR/pause"
    [ "${STUB_VOLUMES:-}" = hang ] && exec /usr/bin/sleep 20 ;;
esac
exit 0
EOF
cat > "$STUB/cp" <<'EOF'
#!/usr/bin/env bash
at() { [[ " ${STUB_AT:-} " == *" $1 "* ]]; }
src=${*: -2:1} dst=${*: -1}
case "$dst" in docker/.env.bak-*)
    [ "${STUB_CP:-}" = gone ] && { /usr/bin/cp "$@" && /usr/bin/rm "$src"; exit; }
    if [ -n "${STUB_CP:-}" ] || at cp; then
        head -c 7 "$src" > "$dst"
        at cp && . "$STUB_DIR/pause"
        [ "${STUB_CP:-}" = short ] && exit 0
        echo "cp: error writing '$dst': No space left on device" >&2
        exit 1
    fi ;;
esac
exec /usr/bin/cp "$@"
EOF
cat > "$STUB/mv" <<'EOF'
#!/usr/bin/env bash
at() { [[ " ${STUB_AT:-} " == *" $1 "* ]]; }
at mv && . "$STUB_DIR/pause"
[ "${STUB_MV:-}" = fail ] && { echo "mv: stub: Permission denied" >&2; exit 1; }
/usr/bin/mv "$@" || exit
at moved && . "$STUB_DIR/pause"
exit 0
EOF
cat > "$STUB/rm" <<'EOF'
#!/usr/bin/env bash
at() { [[ " ${STUB_AT:-} " == *" $1 "* ]]; }
at "rm:${*: -1}" && . "$STUB_DIR/pause"
[ "${STUB_RM_FAIL:-}" = "${*: -1}" ] && { echo "rm: stub: cannot remove '${*: -1}'" >&2; exit 1; }
exec /usr/bin/rm "$@"
EOF
# one stamp for every run: the name of a copy made by an earlier run is taken
printf '#!/usr/bin/env bash\necho 20260101-000000\n' > "$STUB/date"
chmod +x "$STUB"/docker "$STUB"/cp "$STUB"/mv "$STUB"/rm "$STUB"/date

# drive.py OUT SIG ANSWER CMD...: run CMD on a new terminal. ANSWER is typed at the
# question ("-": nothing). SIG (INT TERM HUP TERMPID HUPPID, or "-") is sent each time the
# marker file appears, or at the question when nothing is to be typed. INT is a
# typed Ctrl-C; TERM and HUP go to the group, TERMPID and HUPPID to the script alone. Writes
# what the terminal showed to OUT; exit status as a shell would report it.
cat > "$WORK/drive.py" <<'PYEOF'
import os, pty, select, signal, sys, time

out_file, sig, answer, cmd = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
mark = os.environ["STUB_MARK"]
pid, fd = pty.fork()
if pid == 0:
    # a test suite in the background ignores SIGINT, and a child would keep that
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGPIPE):
        signal.signal(s, signal.SIG_DFL)
    os.execvp(cmd[0], cmd)


def send():
    if sig == "INT":
        os.write(fd, b"\x03")
    elif sig.endswith("PID"):
        os.kill(pid, getattr(signal, "SIG" + sig[:-3]))
    else:
        os.killpg(pid, getattr(signal, "SIG" + sig))


out, asked, sent, status = b"", False, sig == "-", None
deadline = time.monotonic() + 40
while time.monotonic() < deadline:
    if not asked and b"Continue? [y/N]" in out:
        asked = True
        if answer != "-":
            os.write(fd, answer.encode() + b"\n")
    marked = sig != "-" and os.path.exists(mark)
    if marked or (not sent and answer == "-" and asked):
        time.sleep(0.2)
        if marked:
            os.remove(mark)
        send()
        sent = True
    if select.select([fd], [], [], 0.05)[0]:
        try:
            data = os.read(fd, 4096)
        except OSError:
            data = b""
        if not data:
            break
        out += data
    elif status is None:
        done, st = os.waitpid(pid, os.WNOHANG)
        if done:
            status = st
    else:
        break       # ended, and nothing more to read
else:
    os.killpg(pid, signal.SIGKILL)
if status is None:
    status = os.waitpid(pid, 0)[1]
with open(out_file, "wb") as f:
    f.write(out.replace(b"\r", b""))
    if not sent:
        f.write(b"\nTEST: the signal was never sent\n")
code = 128 + os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)
sys.exit(code)
PYEOF

ENV_TEXT='HUGGINGFACE_TOKEN=fake-hf\nPOSTGRES_ADMIN_PASSWORD=fake-pg'
seed() {
    rm -rf "$REPO/docker/env-pending" "$REPO/configs"
    rm -f "$REPO"/docker/.env "$REPO"/docker/.env.bak-*
    mkdir -p "$REPO/configs/authentik" "$REPO/configs/postgres" "$REPO/configs/searxng" "$REPO/docker/env-pending"
    printf '%b\n' "$ENV_TEXT" > "$REPO/docker/.env"
    echo x > "$REPO/configs/authentik/.env"
    echo x > "$REPO/configs/postgres/init.sql"
    echo x > "$REPO/configs/searxng/settings.yml"
    echo pending > "$REPO/docker/env-pending/.env.bak-write-abc123"
}
no_pending() { rm "$REPO/docker/env-pending/.env.bak-write-abc123"; }
RC=0
# run <signal> <answer> [VAR=value ...]: run the copied script on the seeded tree
run() {
    local sig=$1 answer=$2
    shift 2
    # without the stub, reset-secrets.sh would take down the real stacks
    [ -x "$STUB/docker" ] || { echo "no docker stub in $STUB"; exit 1; }
    : > "$WORK/log"
    rm -f "$WORK/mark" "$WORK/mark.done"
    RC=0
    env PATH="$STUB:$PATH" STUB_DIR="$STUB" STUB_LOG="$WORK/log" STUB_MARK="$WORK/mark" "$@" \
        python3 "$WORK/drive.py" "$WORK/out" "$sig" "$answer" bash "$REPO/scripts/reset-secrets.sh" || RC=$?
}
said()     { grep -Eq -- "$1" "$WORK/out"; }
not_said() { ! said "$1"; }
once()     { [ "$(grep -c -- "$1" "$WORK/out")" = 1 ]; }
rc_is()    { [ "$RC" = "$1" ]; }
downs()    { grep -c ' down$' "$WORK/log"; }
downs_are() { [ "$(downs)" = "$1" ]; }
secrets_there() {
    [ "$(cat "$REPO/docker/.env")" = "$(printf '%b' "$ENV_TEXT")" ] \
        && [ -f "$REPO/configs/authentik/.env" ] && [ -f "$REPO/configs/postgres/init.sql" ] \
        && [ -f "$REPO/configs/searxng/settings.yml" ]
}
secrets_gone() {
    [ ! -e "$REPO/docker/.env" ] && [ ! -e "$REPO/configs/authentik/.env" ] \
        && [ ! -e "$REPO/configs/postgres/init.sql" ] && [ ! -e "$REPO/configs/searxng/settings.yml" ]
}
no_copy()  { ! compgen -G "$REPO/docker/.env.bak-2*" > /dev/null; }
pending_untouched() { [ -f "$REPO/docker/env-pending/.env.bak-write-abc123" ]; }
# the run ended before the deletion and left the tree as it was
untouched() {
    check "  docker/.env and the other secrets are unchanged"  secrets_there
    check "  no copy of this run is left"                      no_copy
    check "  says it was stopped before the deletion, once"    once "stopped before anything was deleted"
    check "  does not say the reset is complete"               not_said "Reset complete|Removing docker/.env"
}

echo "A signal at the question"
for sig in INT:130 TERM:143 HUP:129; do
    seed
    run "${sig%:*}" -
    check "SIG${sig%:*}: exits ${sig#*:}"                      rc_is "${sig#*:}"
    check "  says nothing was changed"                         said "Nothing was changed"
    check "  no stack is stopped"                              downs_are 0
    check "  secrets and pending copy are as they were"        eval 'secrets_there && pending_untouched && no_copy'
done

echo "A signal while the stacks are stopped"
for sig in INT:130 TERM:143 HUP:129; do
    for n in 1 5 "$STACKS"; do
        seed
        run "${sig%:*}" y STUB_AT="down:$n"
        check "SIG${sig%:*} in down $n: exits ${sig#*:}"       rc_is "${sig#*:}"
        check "  no further stack is stopped"                  downs_are "$n"
        untouched
        check "  the pending copy keeps its name"              pending_untouched
        check "  names the stack it was stopping"              said "Being stopped at that moment .*: docker/compose\.[a-z]+\.yml"
        check "  names the unfinished write, not start-all"    eval 'said "a write of it did not finish" && not_said "Start the services again"'
        seed
        no_pending
        run "${sig%:*}" y STUB_AT="down:$n"
        check "  without one, says how to start them again"    said "Start the services again with: bash scripts/start-all.sh"
    done
done
seed
run INT y STUB_AT=down:3
check "names the two stacks already stopped"                   said "Stopped: docker/compose.webui.yml docker/compose.agentic.yml$"
check "does not call the interrupted stack a failed one"       not_said "could not stop"
# whatever docker ends with after Ctrl-C, the run ends
seed
run INT y STUB_AT=down:2 STUB_INT_RC=1
check "Ctrl-C, compose exits 1: still exits 130"               rc_is 130
check "  no further stack is stopped"                          downs_are 2
untouched
# To the script alone: it ends once the running call has returned. (It has its own trap
# for these: bash can skip the EXIT trap for a signal that has none.)
for sig in TERM:143 HUP:129; do
    seed
    run "${sig%:*}PID" y STUB_AT=down:2
    check "SIG${sig%:*} to the script alone: exits ${sig#*:}"  rc_is "${sig#*:}"
    check "  only after the call that was running"             test -e "$WORK/mark.done"
    check "  no further stack is stopped"                      downs_are 2
    untouched
done
seed
run - y STUB_DOWN_RC=130 STUB_DOWN_FROM=2 STUB_DOWN_ONLY=1
check "compose ends as interrupted by itself: exits 130"       rc_is 130
check "  no further stack is stopped"                          downs_are 2
untouched
for code in 129 143; do
    seed
    run - y STUB_DOWN_RC="$code" STUB_DOWN_FROM=2 STUB_DOWN_ONLY=1
    check "compose ends with $code: exits $code"               rc_is "$code"
    check "  no further stack is stopped"                      downs_are 2
    untouched
done

echo "A signal while docker/.env is copied or a pending copy renamed"
for sig in INT:130 TERM:143 HUP:129; do
    seed
    run "${sig%:*}" y STUB_AT=cp
    check "SIG${sig%:*} in the copy: exits ${sig#*:}"          rc_is "${sig#*:}"
    untouched
    check "  the pending copy keeps its name"                  pending_untouched
    check "  does not blame the disk"                          not_said "Could not make"
done
seed
run INT y STUB_AT=mv
check "SIGINT in the rename: exits 130"                        rc_is 130
untouched
check "  the pending copy is still somewhere"                  eval 'pending_untouched || compgen -G "$REPO/docker/.env.bak-*-write-abc123" > /dev/null'

seed
started=$SECONDS
run INT y STUB_AT="cp rm:docker/.env.bak-20260101-000000"
check "a second Ctrl-C during the clean-up: still exits 130"   rc_is 130
check "  both moments were reached (the second is ignored)"    eval '(( SECONDS - started >= 3 ))'
untouched

seed
run INT y STUB_AT=moved
check "SIGINT right after a rename: exits 130"                 rc_is 130
check "  says which copy was renamed"                          said "already renamed \(not deleted\): docker/.env.bak-20260101-000000-write-abc123$"
check "  compare before starting anything, no start-all"       eval 'said "Compare docker/.env with the renamed copy" && not_said "start-all.sh \("'
seed
no_pending
rm "$REPO/docker/.env"
run INT y STUB_AT=down:2
check "interrupted without a docker/.env: no start-all advice" eval 'rc_is 130 && not_said "Start the services again with" && said "start-all.sh needs docker/.env"'

echo "A signal during the deletion"
seed
run INT y STUB_AT=rm:docker/.env
check "SIGINT before docker/.env goes: exits 130"              rc_is 130
check "  nothing is deleted yet"                               secrets_there
check "  the copy is kept"                                     cmp -s "$REPO/docker/.env" "$REPO/docker/.env.bak-20260101-000000"
check "  says what is still there"                             said "Still there: docker/.env configs/authentik/.env"
check "  and how to finish"                                    said "Run this again to finish"
for sig in INT:130 TERM:143 HUP:129; do
    seed
    run "${sig%:*}" y STUB_AT=rm:configs/authentik/.env
    check "SIG${sig%:*} between two deletions: exits ${sig#*:}" rc_is "${sig#*:}"
    check "  says what is gone"                                said "Already deleted: docker/.env$"
    check "  and what is left"                                 said "Still there: configs/authentik/.env configs/postgres/init.sql configs/searxng/settings.yml$"
    check "  names the copy of docker/.env, which is whole"    eval 'said "copy of the old docker/.env: docker/.env.bak-20260101-000000" && grep -qx "HUGGINGFACE_TOKEN=fake-hf" "$REPO/docker/.env.bak-20260101-000000"'
    check "  does not say the reset is complete"               not_said "Reset complete"
    run - y
    check "  a second run finishes (exit 0)"                   rc_is 0
    check "  and nothing is left"                              secrets_gone
    check "  the first copy is still whole"                    grep -qx "HUGGINGFACE_TOKEN=fake-hf" "$REPO/docker/.env.bak-20260101-000000"
done
seed
run - y STUB_RM_FAIL=docker/.env
check "docker/.env can't be deleted: exits 1"                  rc_is 1
check "  nothing is deleted, and it says what is there"        eval 'secrets_there && said "Still there: docker/.env"'

echo "A signal after the deletion"
for sig in INT:130 TERM:143 HUP:129; do
    seed
    run "${sig%:*}" y STUB_AT=volume
    check "SIG${sig%:*} after the deletion: exits ${sig#*:}"   rc_is "${sig#*:}"
    check "  says where the kept copy is"                      said "The old docker/.env is kept as docker/.env.bak-20260101-000000$"
    check "  everything is deleted"                            secrets_gone
done

echo "The copy of this run"
seed
run - y STUB_CP=gone
check "docker/.env gone meanwhile: exits 1"                    rc_is 1
check "  the copy, now the only one, is kept"                  grep -qx "HUGGINGFACE_TOKEN=fake-hf" "$REPO/docker/.env.bak-20260101-000000"
check "  says so, not that the secrets are unchanged"          eval 'said "no longer there. Keep this copy: docker/.env.bak-20260101-000000" && not_said "are unchanged"'
# at no moment may ENV_BACKUP, which an early end removes, name an earlier copy
printf '%s\n' "trap 'if [[ \"\${ENV_BACKUP:-}\" == docker/.env.bak-20260101-000000 ]]; then : > \"$WORK/named\"; fi' DEBUG" > "$WORK/watch.sh"
seed
rm -f "$WORK/named"
run - y BASH_ENV="$WORK/watch.sh"
check "the watch sees the copy's name when it is free"         test -e "$WORK/named"
seed
rm -f "$WORK/named"
echo "KEEP=same-stamp" > "$REPO/docker/.env.bak-20260101-000000"
run - y BASH_ENV="$WORK/watch.sh"
check "a name that is taken is never set, not even briefly"    eval 'rc_is 0 && [ ! -e "$WORK/named" ]'

echo "docker/.env is a link"
for how in live dangling; do
    seed
    mkdir -p "$WORK/outside"
    rm -f "$WORK/outside/env"
    [ "$how" = dangling ] || cp "$REPO/docker/.env" "$WORK/outside/env"
    ln -sf "$WORK/outside/env" "$REPO/docker/.env"
    run - y
    check "$how link: exits 1"                                 rc_is 1
    check "  names the target"                                 said "docker/.env is a link to $WORK/outside/env$"
    check "  says nothing was changed, and does not ask"       eval 'said "Nothing was changed" && not_said "Continue\?|Reset complete|removed"'
    check "  the link is still there"                          test -L "$REPO/docker/.env"
    check "  no stack is stopped, nothing is touched"          eval 'downs_are 0 && pending_untouched && no_copy && [ -f "$REPO/configs/authentik/.env" ]'
    [ "$how" = dangling ] || check "  the target is unchanged" test "$(cat "$WORK/outside/env")" = "$(printf '%b' "$ENV_TEXT")"
done
seed
rm "$REPO/docker/.env"
# a dangling link among the rendered files counts as still there
rm "$REPO/configs/postgres/init.sql"
ln -s "$WORK/outside/none" "$REPO/configs/postgres/init.sql"
run INT y STUB_AT=rm:configs/authentik/.env
check "a dangling link not yet deleted: listed as still there" said "Still there: configs/authentik/.env configs/postgres/init.sql configs/searxng/settings.yml$"
check "  and not as deleted"                                   not_said "Already deleted"

echo "Containers still running after the stops"
ln -sfn "$REPO/docker" "$WORK/docker-link"
for dir in "$REPO/docker" "$WORK/docker-link"; do
    seed
    no_pending
    run - y STUB_LEFT="vllm-x|$dir|/compose/compose.inference.yml"
    check "of a stopped stack (${dir##*/}): exits 1"           rc_is 1
    untouched
    check "  names it, with the command"                       said "docker stop vllm-x\)"
done
seed
run - y STUB_LEFT="vllm-x|$REPO/docker|$REPO/docker/compose.inference.yml,$REPO/docker/override.yml"
check "one of several compose files is enough"                 eval 'rc_is 1 && secrets_there'
for other in "$WORK/elsewhere|$REPO/docker/compose.inference.yml" "$REPO/docker|$REPO/docker/compose.local.yml" "|"; do
    seed
    mkdir -p "$WORK/elsewhere"
    run - y STUB_LEFT="other|$other"
    check "not from these stacks (${other##*/}): resets"       eval 'rc_is 0 && secrets_gone'
done
seed
run - y STUB_LEFT="vllm-x|$REPO/docker|$REPO/docker/compose.agentic.yml" STUB_DOWN_RC=1 STUB_DOWN_FROM=2 STUB_DOWN_ONLY=1
check "of the one stack that failed: resets, as before"        eval 'rc_is 0 && secrets_gone && said "did not stop cleanly: docker/compose.agentic.yml"'

echo "Compose can't read docker/.env"
BROKEN_ENV="$ENV_TEXT"'\nBROKEN="never closed'
damaged="$REPO/docker/.env.bak-damaged-20260101-000000"
seed
no_pending
printf '%b\n' "$BROKEN_ENV" > "$REPO/docker/.env"
run - y
check "exits 1, every stack tried"                             eval 'rc_is 1 && downs_are "$STACKS"'
check "  shows Compose's reason"                               said "failed to read .*docker/.env: line 3: unterminated quoted value"
check "  docker/.env is as it was, no copy is left"            eval '[ "$(cat "$REPO/docker/.env")" = "$(printf "%b" "$BROKEN_ENV")" ] && no_copy'
check "  nothing was stopped or changed"                       said "No service was stopped and nothing was changed\."
check "  no advice to start anything"                          not_said "start-all|Start the services"
check "  how to repair or move the file aside"                 said "If the errors above name docker/.env, repair that line \(or the file's permissions\), or move$"
check "  says the moved file holds secrets"                    said "The moved file still holds the old secrets:$"
check "  gives the command"                                    said "  mv -n $REPO/docker/.env $damaged$"
check "  and then to run again"                                said "Then run this again: bash scripts/reset-secrets.sh  \(other errors have to be fixed first\)$"
check "  no plain 'run this again' beside it"                  not_said "To reset, run this again"
check "  the new name is ignored by git"                       git -C "$REAL_ROOT" check-ignore -q "docker/${damaged##*/}"
advice=$(sed -n 's/^.*  \(mv -n .*\)$/\1/p' "$WORK/out")
(cd "$WORK" && eval "$advice")
run - y
check "after that command the reset finishes (exit 0)"         eval 'rc_is 0 && secrets_gone && said "Reset complete"'
check "  the moved file is whole"                              test "$(cat "$damaged")" = "$(printf '%b' "$BROKEN_ENV")"
seed
printf '%b\n' "$BROKEN_ENV" > "$REPO/docker/.env"
run - y
check "with an unfinished write too: names it"                 said "docker/.env: a write of it did not finish .*env_file_complete"
check "  and the pending copy keeps its name"                  pending_untouched
seed
no_pending
rm "$REPO/docker/.env"
run - y STUB_DOWN_RC=1
check "every down fails and no docker/.env: no mv advice"      eval 'rc_is 1 && not_said "mv -n" && said "Fix what the errors above say, then run this again"'

echo "Docker can't be reached"
seed
run - y STUB_PS=fail
check "refused: exits 1"                                       rc_is 1
check "  shows Docker's reason"                                said "permission denied"
check "  says nothing was changed, and does not ask"           eval 'said "Nothing was changed" && not_said "Continue\?"'
check "  no stack is stopped, nothing is touched"              eval 'downs_are 0 && secrets_there && pending_untouched && no_copy'
seed
started=$SECONDS
run - y STUB_PS=hang DOCKER_CALL_TIMEOUT=1
check "hung: exits 1 after the limit"                          eval 'rc_is 1 && (( SECONDS - started < 10 ))'
check "  says Docker did not answer"                           said "Docker did not answer within 1 s"
check "  nothing is touched"                                   eval 'downs_are 0 && secrets_there && said "Nothing was changed"'
seed
run INT - STUB_AT=ps
check "Ctrl-C while Docker is asked: exits 130"                rc_is 130
check "  nothing is touched"                                   eval 'downs_are 0 && secrets_there && not_said "Continue\?"'
# a PATH with what the script needs and no docker at all
mkdir -p "$WORK/nodocker"
for tool in python3 bash dirname cat sed date cp mv rm cmp chmod mktemp grep head timeout readlink printenv; do
    ln -sf "$(command -v "$tool")" "$WORK/nodocker/$tool"
done
seed
run - y PATH="$WORK/nodocker"
check "docker not installed: exits 1"                          rc_is 1
check "  says so"                                              said "docker was not found"
check "  nothing is touched"                                   eval 'secrets_there && pending_untouched && no_copy'

echo "Stacks that don't stop"
seed
run - y STUB_DOWN_RC=1
check "every stack fails: exits 1"                             rc_is 1
check "  every stack was tried"                                downs_are "$STACKS"
untouched
check "  says why"                                             said "No stack could be stopped"
check "  no advice to start what was not stopped"              not_said "Start the services"
seed
run - y STUB_DOWN_RC=1 STUB_DOWN_FROM=4 STUB_PS_AFTER=fail
check "Docker goes away half way: exits 1"                     rc_is 1
untouched
check "  names what was stopped"                               said "Stopped: docker/compose.webui.yml docker/compose.agentic.yml docker/compose.codegen.yml$"
check "  says Docker is gone"                                  said "can no longer be reached"
seed
run - y STUB_DOWN_RC=1 STUB_DOWN_FROM=2 STUB_DOWN_ONLY=1
check "one stack fails: exits 0 and resets, as before"         eval 'rc_is 0 && secrets_gone'
check "  and names it"                                         said "did not stop cleanly: docker/compose.agentic.yml"
seed
started=$SECONDS
run - y STUB_DOWN_SLEEP=20 RESET_STOP_TIMEOUT=1
check "a down that hangs: exits 1 after the limit"             eval 'rc_is 1 && (( SECONDS - started < 10 ))'
check "  no further stack is tried"                            downs_are 2
untouched
check "  names the stack"                                      said "Being stopped at that moment .*docker/compose.agentic.yml"
check "  says Docker did not answer"                           said "Docker did not answer within 1 s \(docker compose\)"
seed
run - y STUB_DOWN_SLEEP=2 DOCKER_CALL_TIMEOUT=1 RESET_STOP_TIMEOUT=20
check "a slow down is not held to the short limit"             eval 'rc_is 0 && secrets_gone && downs_are "$STACKS"'
seed
started=$SECONDS
run - y STUB_VOLUMES=hang DOCKER_CALL_TIMEOUT=1
check "volume ls hangs after the reset: still exit 0"          eval 'rc_is 0 && (( SECONDS - started < 10 ))'
check "  lists the usual volume names and the next steps"      eval 'said "docker volume rm ai-storage_postgres-data" && said "bash scripts/deploy-all.sh"'

echo "docker/.env can't be copied"
for how in full short; do
    seed
    echo "KEEP=older-copy" > "$REPO/docker/.env.bak-20250101-000000"
    echo "KEEP=same-stamp" > "$REPO/docker/.env.bak-20260101-000000"
    run - y STUB_CP="$how"
    check "copy $how: exits 1"                                 rc_is 1
    check "  secrets are unchanged"                            secrets_there
    check "  the pending copy keeps its name"                  pending_untouched
    check "  no half copy is left"                             eval '[ "$(cd "$REPO/docker" && echo .env.bak-*)" = ".env.bak-20250101-000000 .env.bak-20260101-000000" ]'
    check "  earlier copies are kept, also one of this stamp"  eval 'grep -qx KEEP=older-copy "$REPO/docker/.env.bak-20250101-000000" && grep -qx KEEP=same-stamp "$REPO/docker/.env.bak-20260101-000000"'
    check "  says to free space and run again"                 said "free space, then run this again"
    check "  says nothing was deleted, services are stopped"   eval 'once "stopped before anything was deleted" && said "Stopped: docker/compose.webui.yml"'
    check "  names the unfinished write, not start-all"        eval 'said "a write of it did not finish" && not_said "Start the services again"'
done
seed
no_pending
run - y STUB_CP=full
check "no unfinished write: says how to start them again"      said "Start the services again with: bash scripts/start-all.sh"
seed
run - y STUB_MV=fail
check "a pending copy can't be renamed: exits 1"               rc_is 1
untouched
check "  the pending copy keeps its name"                      pending_untouched

echo "A reset that succeeds"
seed
run - y
check "exits 0 and everything is gone"                         eval 'rc_is 0 && secrets_gone'
check "says when the kept copy can be deleted"                 eval 'said "kept as docker/.env.bak-20260101-000000" && said "then you can delete the copy"'
check "  names the copy in that note only once"                once "is kept as docker/.env.bak"
check "no value is printed"                                    not_said "fake-hf|fake-pg"
check "nothing about a run that stopped early"                 not_said "stopped before anything|Nothing was changed"
seed
run - n
check "answering n: exit 0, only 'Aborted.'"                   eval 'rc_is 0 && said "Aborted\." && not_said "Nothing was changed" && secrets_there'

echo ""
echo "passed: $PASSES  failed: $FAILS"
[ "$FAILS" -eq 0 ]
