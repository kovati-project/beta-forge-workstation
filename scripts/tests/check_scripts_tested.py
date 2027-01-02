#!/usr/bin/env python3
"""Fail when a shipped script has no test and is not listed as untested (#682).

Bash and PowerShell have no line coverage here; every script has an entry instead.
TESTED names a test that runs or sources it, UNTESTED says why there is none.
The entries are written by hand: tests run copies, loop over names and reach
libraries through other scripts, so a search for the name is wrong both ways.
The check holds each TESTED entry to what it can see: the test is there, names
the script outside comments, and a CI workflow runs it. It cannot see that the
script really runs: make it `exit 97` and watch the test fail before adding one.

    python3 scripts/tests/check_scripts_tested.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_doc_refs import repo_files  # noqa: E402

SHEBANG = re.compile(rb"#!.*[/ ](ba|da|z|k)?sh(\s|$)")
# Run every script for --help only: not a test of any one of them.
GENERIC = {"scripts/tests/test-script-help.sh"}

T = "scripts/tests/"
LM = "loadout-manager/tests/"

# Script -> the test that runs or sources it. A library the test reaches only
# through a script it runs is (test, that script).
TESTED: dict[str, str | tuple[str, str]] = {
    ".github/requirements/lock.sh": T + "test-lock-scripts.sh",
    "configs/alertmanager/init.sh": LM + "test_alertmanager_config_401.py",
    "configs/drivers/install-nvidia.sh": T + "test-script-defects.sh",
    "configs/drivers/verify-drivers.sh": T + "test-verify-drivers.sh",
    "docker/mcp/lock.sh": T + "test-lock-scripts.sh",
    "loadout-manager/lock.sh": T + "test-lock-scripts.sh",
    "overseer/lock.sh": T + "test-lock-scripts.sh",
    "scripts/authentik-tiles.sh": T + "test-authentik-tiles.sh",
    "scripts/backup.sh": T + "test-backup.sh",
    "scripts/block-copilot-hosts.sh": T + "test-block-copilot-hosts.sh",
    "scripts/check-nvlink.sh": T + "test-check-nvlink.sh",
    "scripts/convert-fp8-block.sh": T + "test-convert-fp8-block.sh",
    "scripts/deploy-all.sh": T + "test-deploy-all-args.sh",
    "scripts/deploy-phase02.sh": T + "test-phase02-storage.sh",
    "scripts/deploy-phase03.sh": T + "test-gpu-safe-start.sh",
    "scripts/deploy-phase04.sh": T + "test-gpu-safe-start.sh",
    "scripts/deploy-phase05.sh": T + "test-gpu-safe-start.sh",
    "scripts/deploy-phase06.sh": T + "test-deploy-phase06-ui.sh",
    "scripts/deploy-phase07.sh": T + "test-gpu-safe-start.sh",
    "scripts/deploy-phase08.sh": T + "test-phase-leftovers.sh",
    "scripts/deploy-phase09.sh": T + "test-phase-leftovers.sh",
    "scripts/deploy-phase10.sh": T + "test-phase-leftovers.sh",
    "scripts/deploy-phase11.sh": T + "test-deploy-phase11-settings.sh",
    "scripts/deploy-phase12.sh": T + "test-script-defects.sh",
    "scripts/deploy-phase13.sh": T + "test-phase13-data-owner.sh",
    "scripts/deploy-ui.sh": T + "test-deploy-ui-switch.sh",
    "scripts/enable-gpu-persistence.sh": T + "test-enable-gpu-persistence.sh",
    "scripts/healthcheck.sh": T + "test-healthcheck.sh",
    "scripts/host-consolidate-checkouts.sh": T + "test-host-consolidate-checkouts.sh",
    "scripts/init-secrets.sh": T + "test-env-file.sh",
    "scripts/install-backup-timer.sh": T + "test-install-backup-timer.sh",
    "scripts/lib/args.sh": (T + "test-gpu-safe-start.sh", "scripts/deploy-phase03.sh"),
    "scripts/lib/boot-services.sh": T + "test-env-file.sh",
    "scripts/lib/caddy-ca.sh": T + "test-phase13-checks.sh",
    "scripts/lib/caddy-checks.sh": T + "test-phase13-checks.sh",
    "scripts/lib/container-helpers.sh": T + "test-script-defects.sh",
    "scripts/lib/data-disk.sh": T + "test-data-disk.sh",
    "scripts/lib/databases.sh": T + "test-script-defects.sh",
    "scripts/lib/db-roles.sh": T + "test-db-role-passwords.sh",
    "scripts/lib/docker-limit.sh": T + "test-healthcheck.sh",
    "scripts/lib/docker-logs.sh": T + "test-docker-logs.sh",
    "scripts/lib/validate-docker.sh": T + "test-validate-docker.sh",
    "scripts/lib/env-file.sh": T + "test-env-file.sh",
    "scripts/lib/first-owner.sh": T + "test-healthcheck.sh",
    "scripts/lib/hf-hub.sh": T + "test-setup-scripts.sh",
    "scripts/lib/jupyter-gpu.sh": T + "test-lib-gpu0-network.sh",
    "scripts/lib/jupyter-token.sh": T + "test-env-file.sh",
    "scripts/lib/langfuse-salt.sh": T + "test-env-file.sh",
    "scripts/lib/loadout-network.sh": T + "test-lib-gpu0-network.sh",
    "scripts/lib/loadout-state.sh": T + "test-lib-gpu0-network.sh",
    "scripts/lib/mcp-token.sh": T + "test-env-file.sh",
    "scripts/lib/n8n-key.sh": T + "test-env-file.sh",
    "scripts/lib/nvidia-driver.sh": T + "test-script-defects.sh",
    "scripts/lib/optional-services.sh": T + "test-env-file.sh",
    "scripts/lib/phase-warnings.sh": T + "test-deploy-all-args.sh",
    "scripts/lib/comfyui-manager.sh": T + "test-deploy-partial-installs.sh",
    "scripts/lib/phase13-networks.sh": T + "test-phase13-networks.sh",
    "scripts/lib/ssh-access.sh": T + "test-phase-leftovers.sh",
    "scripts/lib/storage-owner.sh": T + "test-storage-owner.sh",
    "scripts/lib/vllm-image.sh": (T + "test-convert-fp8-block.sh", "scripts/convert-fp8-block.sh"),
    "scripts/lib/wait-helpers.sh": T + "test-phase-leftovers.sh",
    "scripts/lib/webui-admin.sh": T + "test-env-file.sh",
    "scripts/lib/workstation-host.sh": T + "test-env-file.sh",
    "scripts/mark-data-disk.sh": T + "test-data-disk.sh",
    "scripts/migrate-network.sh": T + "test-migrate-network.sh",
    "scripts/predeploy-check.sh": T + "test-predeploy-env-keys.sh",
    "scripts/pull-voice-models.sh": T + "test-setup-scripts.sh",
    "scripts/release.sh": T + "test-release.sh",
    "scripts/reset-secrets.sh": T + "test-script-defects.sh",
    "scripts/security-hardening-audit.sh": T + "test-audit-hardcoded-secrets.sh",
    "scripts/setup-minio-buckets.sh": T + "test-env-file.sh",
    "scripts/setup-phase08.sh": T + "test-setup-scripts.sh",
    "scripts/setup-sso.sh": T + "test-setup-sso.sh",
    "scripts/setup-storage-phase04.sh": T + "test-script-defects.sh",
    "scripts/setup-storage-phase07.sh": T + "test-script-defects.sh",
    "scripts/setup-storage.sh": T + "test-script-defects.sh",
    "scripts/setup-systemd-service.sh": T + "test-script-defects.sh",
    "scripts/setup-ufw.sh": T + "test-setup-ufw.sh",
    "scripts/stage-hf-upload.sh": T + "test-stage-hf-upload.sh",
    "scripts/start-all.sh": T + "test-gpu-safe-start.sh",
    "scripts/sync-checkpoints.sh": T + "test-sync-checkpoints.sh",
    "scripts/test-coding-agent.ps1": LM + "test_coding_agent_ps1.py",
    "scripts/update-system.sh": T + "test-update-system-model-remove.sh",
    "scripts/update.sh": T + "test-update-target.sh",
    "scripts/validate-phase03.sh": T + "test-validate-phase03.sh",
    "scripts/validate-phase04.sh": T + "test-validate-phases.sh",
    "scripts/validate-phase05.sh": T + "test-validate-phases.sh",
    "scripts/validate-phase06.sh": T + "test-validate-phases.sh",
    "scripts/validate-phase07.sh": T + "test-phase-leftovers.sh",
    "scripts/validate-phase08.sh": T + "test-phase08-mounts.sh",
    "scripts/validate-phase09.sh": T + "test-validate-phases.sh",
    "scripts/validate-phase10.sh": T + "test-validate-phases.sh",
    "scripts/validate-phase11.sh": T + "test-validate-phase11.sh",
    "scripts/validate-phase12.sh": T + "test-validate-phase12.sh",
    "scripts/validate-phase13.sh": T + "test-phase13-networks.sh",
    "sync-and-deploy.ps1": LM + "test_sync_and_deploy_ps1.py",
}

# Script -> why it has no test. This list only gets shorter.
UNTESTED: dict[str, str] = {
    "scripts/archive/deploy-integration-2026-11.sh": "archived one-off deploy; a test only reads its text",
}


def scripts(root: Path, files: set[str]) -> set[str]:
    """Every shell and PowerShell script in the repository, tests apart."""
    found = set()
    for f in files:
        if "tests" in f.split("/")[:-1]:
            continue
        name = f.rsplit("/", 1)[-1]
        if name.endswith((".sh", ".sh.in", ".ps1")):
            found.add(f)
        elif "." not in name and not (root / f).is_symlink():
            with (root / f).open("rb") as handle:
                if SHEBANG.match(handle.readline(200)):
                    found.add(f)
    return found


def code(path: Path) -> str:
    """The file without its comment lines."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def names(text: str, script: str) -> bool:
    name = re.escape(script.rsplit("/", 1)[-1])
    return bool(re.search(rf"(?<![\w.-]){name}(?![\w-])", text))


def in_ci(test: str, workflows: str) -> bool:
    if re.fullmatch(r"loadout-manager/tests/test_\w+\.py", test):
        # the whole suite: pytest with no file named, run in loadout-manager/
        return bool(re.search(r"run: python3? -m pytest(?![^\n]*tests/)[^\n]*\n"
                              r"\s*working-directory: loadout-manager\s*$", workflows, re.M))
    return bool(re.search(rf"\b(bash|sh|python3?) {re.escape(test)}(?![\w.-])", workflows))


def check(root: Path, tested: dict, untested: dict[str, str]) -> list[str]:
    """Return one line per problem."""
    files = repo_files(root)
    shipped = scripts(root, files)
    workflows = "\n".join(code(root / f) for f in sorted(files)
                          if f.startswith(".github/workflows/"))
    problems = []

    for script in sorted(shipped - set(tested) - set(untested)):
        problems.append(f"{script}: no test is recorded. Write one that runs it and add it to "
                        "TESTED, or add it to UNTESTED with the reason.")
    for script in sorted(set(tested) & set(untested)):
        problems.append(f"{script}: has a test now (TESTED): remove it from UNTESTED.")
    for script in sorted((set(tested) | set(untested)) - shipped):
        problems.append(f"{script}: no such script: remove its entry.")
    for script, reason in sorted(untested.items()):
        if not reason.strip():
            problems.append(f"{script}: say in UNTESTED why it has no test.")

    for script, entry in sorted(tested.items()):
        if script not in shipped:
            continue
        test, via = entry if isinstance(entry, tuple) else (entry, None)
        wrong = None
        if test not in files:
            wrong = f"its test {test} is gone"
        elif test in GENERIC:
            wrong = f"{test} runs every script and is not a test of this one"
        elif not in_ci(test, workflows):
            wrong = f"no CI workflow runs {test}"
        elif via is None:
            if not names(code(root / test), script):
                wrong = f"{test} does not name it"
        elif via not in shipped:
            wrong = f"{via}, which should source it, is gone"
        elif not names(code(root / test), via):
            wrong = f"{test} does not name {via}"
        elif not any(re.match(r"\s*(source|\.)\s", line) and names(line, script)
                     for line in code(root / via).splitlines()):
            wrong = f"{via} does not source it"
        if wrong:
            problems.append(f"{script}: {wrong}. Point its TESTED entry at a test that runs it, "
                            "or move it to UNTESTED with the reason.")
    return problems


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    problems = check(root, TESTED, UNTESTED)
    for line in problems:
        print(line)
    total = len(scripts(root, repo_files(root)))
    print(f"{total} scripts, {len(TESTED)} tested, {len(UNTESTED)} listed as untested")
    if problems:
        print(f"{len(problems)} problem(s). The lists are in scripts/tests/check_scripts_tested.py.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
