"""sync-and-deploy.ps1 against a fake workstation: two temp directories.

The script runs from a scratch git repository. PATH holds only stubs and links to
a few tools. The `ssh` stub refuses every host but "testhost" and every command
that does not name the fake target, and runs the command there with bash; the
`git` and `rsync` stubs refuse what the script has no business doing and then run
the real program on local directories. The host's deploy-all.sh is a stub that
records its arguments. No network, ssh or host is involved.

Needs PowerShell (`pwsh`, on GitHub's Linux runners), bash and rsync.

What this can NOT prove: anything Windows does differently (PowerShell 5.1
argument passing, CRLF checkouts, a Windows rsync) or how a real ssh and a remote
rsync treat paths with spaces.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SHELL = shutil.which("pwsh")
RSYNC = shutil.which("rsync")
pytestmark = pytest.mark.skipif(os.name == "nt" or not SHELL or not RSYNC,
                                reason="needs PowerShell, rsync and POSIX stubs")

TOOLS = ("bash", "sh", "env", "cat", "mkdir", "tar", "base64", "sed", "head", "date", "chmod", "ls")

# One program for all stubs: argv[1] says which.
FAKE = r'''
import json, os, subprocess, sys

name, args = sys.argv[1], sys.argv[2:]
conf = json.loads(open(os.environ["FAKE_CONF"]).read())


def log(**entry):
    with open(conf["log"], "a") as handle:
        handle.write(json.dumps({"tool": name, "args": args, "cwd": os.getcwd(), **entry}) + "\n")


def refuse(why):
    log(refused=why)
    sys.stderr.write(f"stub {name}: {why}: {args}\n")
    sys.exit(99)


log()
if name == "ssh":
    rest = args[1:] if args[:1] == ["-t"] else args
    if len(rest) != 2 or rest[0] != "testhost":
        refuse("unexpected host or arguments")
    command = rest[1]
    for part, code in conf["fail_ssh"].items():
        if part in command:
            sys.exit(code)
    if conf["dir"] not in command:
        refuse("the command does not name the target")
    env = dict(os.environ, HOME=conf["remote_HOME"])
    code = subprocess.call(["bash", "-c", command], env=env, cwd=conf["host_home"])
    for part, after in conf["fail_ssh_after"].items():
        if part in command:
            sys.exit(after)
    sys.exit(code)
if name == "git":
    words = list(args)
    while words[:1] in (["-C"], ["-c"]):
        words = words[2:]
    if words[0] not in ("rev-parse", "status", "ls-tree", "archive", "pull", "fetch",
                        "log", "diff"):
        refuse("unexpected git command")
    code = subprocess.call([conf["git"], *args])
    sys.exit(conf["fail_git"].get(words[0], code))
if name == "rsync":
    if args[-2] != "./" or not args[-1].startswith("testhost:"):
        refuse("unexpected source or destination")
    if conf["fail_rsync"]:
        sys.exit(conf["fail_rsync"])
    dest = args[-1][len("testhost:"):]
    if dest.startswith("~/"):
        dest = os.path.join(conf["host_home"], dest[2:].lstrip("/"))
    if not dest.startswith(conf["root"] + "/"):
        refuse("destination outside the test directory")
    sys.exit(subprocess.call([conf["rsync"], *args[:-1], dest]))
refuse("unexpected program")
'''


def write(root: Path, name: str, text: str = "x\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def snapshot(root: Path) -> dict:
    """Every file and its content, git's own directory apart."""
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(root).parts}


class World:
    def __init__(self, root: Path):
        self.root = root
        self.local = root / "my repo"          # the Windows side
        self.host_home = root / "host home"
        self.deploys = root / "deploys"
        # The host's $HOME as its shell sees it. Relative (commands start in
        # host_home), so that a temp directory with a space does not get into it.
        self.remote_home = "."
        self.stubs = root / "stubs"
        self.log = root / "calls"
        for path in (self.local, self.host_home, self.stubs, root / "tools", root / "home"):
            path.mkdir()
        for tool in TOOLS:
            (root / "tools" / tool).symlink_to(shutil.which(tool))
        (root / "fake.py").write_text(FAKE)
        for name in ("ssh", "git", "rsync", "scp", "sudo", "docker"):
            stub = self.stubs / name
            stub.write_text(f'#!{shutil.which("sh")}\n'
                            f'exec "{sys.executable}" -I "{root}/fake.py" {name} "$@"\n')
            stub.chmod(0o755)
        self.env = {
            "PATH": f"{self.stubs}:{root / 'tools'}", "HOME": str(root / "home"),
            "FAKE_CONF": str(root / "conf.json"),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "POWERSHELL_TELEMETRY_OPTOUT": "1", "POWERSHELL_UPDATECHECK": "Off",
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        }

        shutil.copy(REPO / "sync-and-deploy.ps1", self.local)
        shutil.copy(REPO / ".gitignore", self.local)
        write(self.local, "scripts/deploy-all.sh",
              f'echo "$PWD|$*" >> "{self.deploys}"\nexit ${{STUB_DEPLOY_RC:-0}}\n')
        write(self.local, "scripts/tool.py")
        write(self.local, "configs/app.conf", "v1\n")
        self.git(self.local, "init", "-q", "-b", "main")
        self.commit("one")

    def git(self, where: Path, *args: str) -> str:
        return subprocess.run([shutil.which("git"), "-C", str(where), *args], env=self.env,
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message: str) -> str:
        self.git(self.local, "add", "-A")
        self.git(self.local, "commit", "-q", "-m", message)
        return self.head(self.local)

    def head(self, where: Path) -> str:
        return self.git(where, "rev-parse", "HEAD")

    def clone(self, name: str = "host checkout") -> Path:
        host = self.root / name
        subprocess.run([shutil.which("git"), "clone", "-q", str(self.local), str(host)],
                       env=self.env, check=True, capture_output=True)
        return host

    def run(self, *args, target="", host="testhost", env=None,
            fail_ssh=None, fail_git=None, fail_rsync=0, expect="", fail_ssh_after=None):
        """Run the script; `target` is the -RemoteDir, a path or ~/path."""
        target = str(target)
        passed, target = target, target or str(expect)
        quoted = "~/'%s'" % target[2:] if target.startswith("~/") else f"'{target}'"
        (self.root / "conf.json").write_text(json.dumps({
            "log": str(self.log), "root": str(self.root), "dir": quoted,
            "host_home": str(self.host_home), "remote_HOME": self.remote_home, "git": shutil.which("git"), "rsync": RSYNC,
            "fail_ssh": fail_ssh or {}, "fail_git": fail_git or {}, "fail_rsync": fail_rsync,
            "fail_ssh_after": fail_ssh_after or {}}))
        self.log.write_text("")
        self.deploys.unlink(missing_ok=True)
        command = [SHELL, "-NoProfile", "-NonInteractive", "-File",
                   str(self.local / "sync-and-deploy.ps1")]
        if host is not None:
            command += ["-Host", host]
        if passed:
            command += ["-RemoteDir", passed]
        done = subprocess.run(command + list(args), env={**self.env, **(env or {})},
                              cwd=self.root, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
        done.text = done.stdout + done.stderr
        refused = [c for c in self.calls() if "refused" in c]
        assert not refused, f"a stub refused: {refused}\n{done.text}"
        return done

    def calls(self, tool: str | None = None) -> list:
        entries = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [e for e in entries if tool is None or e["tool"] == tool]

    def deployed(self) -> list:
        """(directory, arguments) of each run of the host's deploy-all.sh."""
        if not self.deploys.exists():
            return []
        return [tuple(line.split("|", 1)) for line in self.deploys.read_text().splitlines()]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def stamp(target: Path) -> dict:
    text = (target / "scripts" / ".deployed-commit").read_text()
    return dict(line.split("=", 1) for line in text.splitlines())


def ok(done):
    assert done.returncode == 0, done.text
    return done


def failed(done, words=""):
    assert done.returncode != 0, done.text
    # PowerShell wraps a thrown message, where depends on the length of the paths,
    # and colours it: compare without colours and spaces.
    text = re.sub(r"\x1b\[[0-9;]*m", "", done.text).replace("|", "")
    assert "".join(words.split()) in "".join(text.split()), done.text
    return done


# -- refused before anything is contacted -------------------------------------

@pytest.mark.parametrize("args, kwargs, words", [
    ((), {"host": None}, "No workstation given"),
    ((), {"host": "-oProxyCommand=x"}, "Invalid -Host"),
    ((), {"host": "test host"}, "Invalid -Host"),
    ((), {"host": "test'host"}, "Invalid -Host"),
    ((), {"target": "relative/dir"}, "Invalid -RemoteDir"),
    ((), {"target": "/a'b"}, "Invalid -RemoteDir"),
    ((), {"target": '/a"b'}, "Invalid -RemoteDir"),
    (("-Delete",), {}, "-Delete only applies"),
    (("-Method", "Archive", "-Delete"), {}, "-Delete only applies"),
    (("-Method", "Copy"), {}, "Copy"),
    (("-Deploy", "-From", "8"), {}, "From"),
    (("-Deploy", "-Phase", "13;x"), {}, "Phase"),
])
def test_bad_arguments_contact_nothing(world, args, kwargs, words):
    failed(world.run(*args, **{"target": world.root / "t", **kwargs}), words)
    assert world.calls() == [] and world.deployed() == []


def test_host_and_directory_from_the_environment(world):
    host = world.clone()
    # expect= only tells the ssh stub what to look for; -RemoteDir is not passed.
    ok(world.run(host=None, expect=host,
                 env={"WORKSTATION_HOST": "testhost", "WORKSTATION_REPO_DIR": str(host)}))
    assert world.calls("ssh")[0]["args"][0] == "testhost"
    assert stamp(host)["full"] == world.head(world.local)


def test_an_unreachable_host_stops_at_the_first_command(world):
    failed(world.run("-Deploy", target=world.root / "t", fail_ssh={"if [ -d": 255}), "exit 255")
    assert len(world.calls("ssh")) == 1 and world.deployed() == []


# -- -Method Pull --------------------------------------------------------------

def test_pull_fast_forwards_and_stamps_without_deploying(world):
    host = world.clone()
    write(world.local, "configs/app.conf", "v2\n")
    new = world.commit("two")
    write(world.local, "configs/app.conf", "not committed\n")
    done = ok(world.run(target=host))
    assert world.head(host) == new
    assert (host / "configs/app.conf").read_text() == "v2\n"
    assert "uncommitted changes are NOT deployed" in done.text
    assert "differs from local HEAD" not in done.text
    assert stamp(host)["full"] == new and stamp(host)["branch"] == "main"
    assert stamp(host)["dirty"] == "false"
    assert world.deployed() == [] and world.calls("rsync") == []


def test_pull_says_when_the_host_is_not_at_the_local_commit(world):
    host = world.clone()
    write(world.local, "configs/app.conf", "v2\n")
    world.commit("two")
    world.git(host, "remote", "set-url", "origin", str(world.clone("stale origin")))
    world.git(world.root / "stale origin", "reset", "-q", "--hard", "HEAD~1")
    done = ok(world.run(target=host))
    assert "differs from local HEAD" in done.text


def test_a_failed_pull_is_not_followed_by_a_deploy(world):
    host = world.clone()
    write(host, "host-only.conf", "host's own\n")
    world.git(host, "add", "-A")
    world.git(host, "commit", "-q", "-m", "host")
    write(world.local, "configs/app.conf", "v2\n")
    world.commit("two")
    before = world.head(host)
    failed(world.run("-Deploy", target=host), "failed (exit")
    assert world.head(host) == before and world.deployed() == []
    assert not (host / "scripts/.deployed-commit").exists()


@pytest.mark.parametrize("kind", ["dir", "none"])
def test_pull_needs_a_git_checkout(world, kind):
    target = world.root / "t"
    if kind == "dir":
        target.mkdir()
    failed(world.run("-Deploy", target=target), "is not a git checkout")
    assert len(world.calls("ssh")) == 1 and world.deployed() == []


def test_pull_stops_when_git_cannot_use_the_checkout(world):
    host = world.clone()
    failed(world.run("-Deploy", target=host, fail_ssh={"rev-parse --git-dir": 128}),
           "git cannot use")
    assert not any(" pull " in c["args"][-1] for c in world.calls("ssh"))
    assert world.deployed() == []


# -- -Deploy -------------------------------------------------------------------

@pytest.mark.parametrize("args, expected", [
    ((), ""),
    (("-Phase", "13", "-From", "02", "-To", "05"), "--phase 13"),
    (("-From", "08"), "--from 08"),
    (("-From", "02", "-To", "05", "-Validate"), "--from 02 --to 05 --validate"),
])
def test_deploy_runs_deploy_all_in_the_target(world, args, expected):
    host = world.clone("host with space")
    ok(world.run("-Deploy", *args, target=host))
    assert world.deployed() == [(str(host), expected)]
    assert world.calls("ssh")[-1]["args"][:2] == ["-t", "testhost"]


def test_a_failed_deploy_gives_its_exit_code(world):
    host = world.clone()
    done = world.run("-Deploy", target=host, env={"STUB_DEPLOY_RC": "7"})
    assert done.returncode == 7 and "All done" not in done.text, done.text


def test_sync_only_wins_over_deploy(world):
    ok(world.run("-Deploy", "-SyncOnly", target=world.clone()))
    assert world.deployed() == []


# -- -DryRun -------------------------------------------------------------------

@pytest.mark.parametrize("method", ["Pull", "Archive", "Rsync"])
def test_dry_run_changes_nothing(world, method):
    if method == "Pull":
        target = world.clone()
    else:
        target = world.root / "t"
        write(target, "stale.txt")
    write(world.local, "configs/app.conf", "v2\n")
    world.commit("two")
    before, local = snapshot(target), snapshot(world.local)
    head = world.head(target) if method == "Pull" else None
    extra = ("-Delete",) if method == "Rsync" else ()
    done = ok(world.run("-Method", method, "-DryRun", *extra, target=target))
    assert snapshot(target) == before and snapshot(world.local) == local
    assert head is None or world.head(target) == head
    assert world.deployed() == [] and "Sync dry run complete" in done.text


def test_dry_run_does_not_create_the_target(world):
    ok(world.run("-Method", "Archive", "-DryRun", target=world.root / "t"))
    assert not (world.root / "t").exists()


def test_dry_run_deploy_only_lists_and_gives_the_exit_code(world):
    host = world.clone()
    done = world.run("-Deploy", "-DryRun", "-Phase", "06", target=host,
                     env={"STUB_DEPLOY_RC": "3"})
    assert done.returncode == 3, done.text
    assert world.deployed() == [(str(host), "--phase 06 --dry-run")]


# -- -Method Archive -----------------------------------------------------------

UNTRACKED = ("docker/.env", "configs/postgres/init.sql", "notes.txt")


@pytest.mark.parametrize("where", ["t", "tar get with space", "~/bw dir"])
def test_archive_sends_the_committed_files_only(world, where):
    target = world.host_home / where[2:] if where.startswith("~/") else world.root / where
    for name in UNTRACKED:
        write(world.local, name, "SECRET\n")
    write(world.local, "configs/app.conf", "not committed\n")
    done = ok(world.run("-Method", "Archive", "-Deploy",
                        target=where if where.startswith("~/") else target))
    sent = snapshot(target)
    assert sent.pop("scripts/.deployed-commit")
    assert sent.pop(".synced-copy") == b""
    assert sorted(sent) == sorted(world.git(world.local, "ls-files").splitlines())
    assert sent["configs/app.conf"] == b"v1\n"
    assert "only committed files" in done.text
    assert stamp(target)["full"] == world.head(world.local)
    assert stamp(target)["dirty"] == "false"
    assert world.deployed() == [(str(target), "")]


@pytest.mark.parametrize("method", ["Archive", "Rsync"])
def test_copying_into_a_git_checkout_needs_force(world, method):
    host = world.clone()
    write(world.local, "configs/app.conf", "version two\n")   # rsync compares size and time
    world.commit("two")
    before = snapshot(host)
    failed(world.run("-Method", method, "-Deploy", target=host), "only with -Force")
    assert snapshot(host) == before and world.deployed() == []
    assert world.calls("rsync") == []
    ok(world.run("-Method", method, "-Force", target=host))
    assert (host / "configs/app.conf").read_text() == "version two\n"


@pytest.mark.parametrize("fail, words", [
    ({"fail_git": {"archive": 1}}, "git archive failed"),
    ({"fail_ssh": {"tar -x": 2}}, ""),                                  # nothing read
    ({"fail_ssh_after": {"tar -x": 2}}, "ssh tar -x failed (exit 2)"),  # all read
    ({"fail_ssh": {"mkdir -p": 1}}, "failed (exit 1)"),
])
def test_a_failed_archive_is_not_stamped_or_deployed(world, fail, words):
    target = world.root / "t"
    failed(world.run("-Method", "Archive", "-Deploy", target=target, **fail), words)
    assert not (target / "scripts/.deployed-commit").exists()
    assert world.deployed() == []


def test_a_failed_stamp_is_not_followed_by_a_deploy(world):
    failed(world.run("-Method", "Archive", "-Deploy", target=world.root / "t",
                     fail_ssh={"base64 -d": 1}), "failed (exit 1)")
    assert world.deployed() == []


# -- -Method Rsync -------------------------------------------------------------

# What must stay on the Windows machine, and the host's own copy on the host.
PRIVATE = (
    "docker/.env", "configs/authentik/.env", "extra/prod.env", "docker/.env.bak-20260101",
    "docker/.env.local", "docker/.env.old", "docker/prod.env.old",
    "docker/.env - Copy", "docker/.env (1)", "docker/.env_old", "docker/.env2", "docker/.env~",
    "docker/#.env#", "docker/.ENV", "docker/postgres-roles.bak-1.sql", "configs/postgres/init.sql",
    "configs/searxng/settings.yml", ".claude/settings.local.json", "plan/notes.md",
    "distro/x", "ui/node_modules/m.js", "lib/__pycache__/m.pyc", "loadout-manager/static/app.js",
    "scripts/.last-applied-commit", "scripts/.resume-loadout", "scripts/.data-disk", "debug.log",
)


@pytest.mark.parametrize("where", ["t", "tar get with space", "~/bw"])
def test_rsync_sends_the_working_tree_without_private_files(world, where):
    target = world.host_home / where[2:] if where.startswith("~/") else world.root / where
    for name in PRIVATE:
        write(world.local, name, "SECRET\n")
    write(world.local, "configs/app.conf", "not committed\n")
    write(world.local, "configs/new.conf", "untracked\n")
    write(world.local, "docker/.env.example", "template\n")
    done = ok(world.run("-Method", "Rsync", "-Deploy",
                        target=where if where.startswith("~/") else target))
    sent = snapshot(target)
    assert [name for name in PRIVATE if name in sent] == []
    assert not (target / ".git").exists()
    assert sent["configs/app.conf"] == b"not committed\n"
    assert sent["configs/new.conf"] == b"untracked\n"
    assert sent["docker/.env.example"] == b"template\n"
    assert os.access(target / "scripts/deploy-all.sh", os.X_OK)
    assert os.access(target / "scripts/tool.py", os.X_OK)
    assert stamp(target)["dirty"] == "true"
    assert "uncommitted changes were deployed" in done.text
    assert world.calls("rsync")[0]["cwd"] == str(world.local)
    assert world.deployed() == [(str(target), "")]


def test_rsync_of_a_clean_tree_is_stamped_clean(world):
    ok(world.run("-Method", "Rsync", target=world.root / "t"))
    assert stamp(world.root / "t")["dirty"] == "false"


@pytest.mark.parametrize("delete", [False, True])
def test_rsync_deletes_only_when_asked_and_never_the_hosts_own_files(world, delete):
    target = world.root / "t"
    ok(world.run("-Method", "Rsync", target=target))     # an earlier copy
    for name in PRIVATE:
        write(target, name, "host\n")
    write(target, "gone.txt", "old\n")
    ok(world.run("-Method", "Rsync", *(["-Delete"] if delete else []), target=target))
    left = snapshot(target)
    assert {name: left.get(name) for name in PRIVATE} == dict.fromkeys(PRIVATE, b"host\n")
    assert ("gone.txt" in left) is not delete


# Named in an --exclude of its own, so kept whether or not the target has a .gitignore.
HOST_RENDERED = ("docker/.env", "docker/.env.local", "configs/postgres/init.sql", "configs/searxng/settings.yml",
                 "configs/sso-ca/caddy-root.crt",
                 "loadout-manager/static/app.js", "scripts/.last-applied-commit",
                 "scripts/.resume-loadout", "scripts/.data-disk")


def test_delete_on_a_first_copy_spares_what_the_host_renders(world):
    target = world.root / "t"
    for name in HOST_RENDERED:
        write(target, name, "host\n")
    write(target, "gone.txt", "old\n")
    ok(world.run("-Method", "Rsync", "-Delete", "-Force", target=target))
    left = snapshot(target)
    assert {name: left.get(name) for name in HOST_RENDERED} == dict.fromkeys(HOST_RENDERED, b"host\n")
    assert "gone.txt" not in left


@pytest.mark.parametrize("fail, words", [
    ({"fail_rsync": 23}, "rsync failed (exit 23)"),
    ({"fail_ssh": {"chmod +x": 1}}, "failed (exit 1)"),
])
def test_a_failed_rsync_is_not_stamped_or_deployed(world, fail, words):
    target = world.root / "t"
    target.mkdir()
    failed(world.run("-Method", "Rsync", "-Deploy", target=target, **fail), words)
    assert not (target / "scripts/.deployed-commit").exists()
    assert world.deployed() == []


def test_rsync_missing(world):
    (world.stubs / "rsync").unlink()
    target = world.root / "t"
    failed(world.run("-Method", "Rsync", "-Deploy", target=target), "rsync not found")
    assert not target.exists() and world.deployed() == []


# -- targets and sources that are easy to get wrong ----------------------------

@pytest.mark.parametrize("method", ["Archive", "Rsync"])
def test_a_worktree_as_target_needs_force(world, method):
    # In a `git worktree` or a submodule, .git is a file and not a directory.
    target = world.root / "worktree"
    world.git(world.local, "worktree", "add", "-q", "--detach", str(target))
    before = snapshot(target)
    failed(world.run("-Method", method, target=target), "only with -Force")
    assert snapshot(target) == before


def test_rsync_neither_sends_nor_deletes_a_git_file(world):
    tree = world.root / "local worktree"
    world.git(world.local, "worktree", "add", "-q", "--detach", str(tree))
    world.local = tree
    target = world.root / "t"
    ok(world.run("-Method", "Rsync", target=target))
    assert not (target / ".git").exists()
    write(target, ".git", "host's own\n")
    ok(world.run("-Method", "Rsync", "-Delete", "-Force", target=target))
    assert (target / ".git").read_text() == "host's own\n"


@pytest.mark.parametrize("where", ["t", "~/", "~/bw"])
def test_delete_needs_an_earlier_copy_or_force(world, where):
    target = world.host_home / where[2:] if where.startswith("~/") else world.root / where
    write(target, "documents/letter.txt", "host\n")
    before = snapshot(target)
    given = where if where.startswith("~/") else target
    failed(world.run("-Method", "Rsync", "-Delete", "-Deploy", target=given),
           "held files before this script copied to it")
    assert snapshot(target) == before
    assert world.calls("rsync") == [] and world.deployed() == []
    done = ok(world.run("-Method", "Rsync", "-Delete", "-DryRun", target=given))
    assert "-Delete needs -Force here" in done.text and "deleting documents/" in done.text
    assert snapshot(target) == before


@pytest.mark.parametrize("method", ["Archive", "Rsync"])
def test_copying_into_a_used_directory_does_not_make_it_ours(world, method):
    target = world.root / "t"
    write(target, "documents/letter.txt", "host\n")
    ok(world.run("-Method", method, target=target))
    failed(world.run("-Method", "Rsync", "-Delete", target=target),
           "held files before this script copied to it")
    assert (target / "documents/letter.txt").exists()
    ok(world.run("-Method", "Rsync", "-Delete", "-Force", target=target))
    assert not (target / "documents").exists()
    write(target, "gone.txt")
    ok(world.run("-Method", "Rsync", "-Delete", target=target))     # ours since -Force
    assert not (target / "gone.txt").exists()


@pytest.mark.parametrize("first", ["none", "empty", "failed", "Archive"])
def test_delete_needs_no_force_in_our_own_copy(world, first):
    target = world.root / "t"
    if first == "empty":
        target.mkdir()
    if first == "failed":
        failed(world.run("-Method", "Rsync", target=target, fail_rsync=23))
    if first == "Archive":
        ok(world.run("-Method", "Archive", target=target))
    if first in ("failed", "Archive"):
        write(target, "gone.txt")
    ok(world.run("-Method", "Rsync", "-Delete", target=target))
    assert not (target / "gone.txt").exists() and (target / "configs/app.conf").exists()


def test_a_directory_that_cannot_be_listed_is_not_taken_for_empty(world):
    target = world.root / "t"
    write(target, "letter.txt", "host\n")
    target.chmod(0o300)
    try:
        if os.access(target, os.R_OK):
            pytest.skip("root can list every directory")
        failed(world.run("-Method", "Rsync", "-Delete", target=target),
               "held files before this script copied to it")
    finally:
        target.chmod(0o700)
    assert sorted(snapshot(target)) == ["letter.txt"]


def test_a_marker_on_this_side_is_not_sent(world):
    # The local tree can itself be a copy made by this script.
    write(world.local, ".synced-copy")
    (world.local / ".gitignore").write_text("")
    target = world.root / "t"
    write(target, "letter.txt", "host\n")
    ok(world.run("-Method", "Rsync", target=target))
    assert not (target / ".synced-copy").exists()


def test_force_into_a_git_checkout_leaves_no_marker(world):
    host = world.clone()
    ok(world.run("-Method", "Rsync", "-Force", target=host))
    assert not (host / ".synced-copy").exists()


def test_a_home_directory_with_a_space(world):
    world.remote_home = str(world.host_home)
    assert " " in world.remote_home
    ok(world.run("-Method", "Archive", "-Deploy", target="~/bw dir"))
    assert world.deployed() == [(str(world.host_home / "bw dir"), "")]
